"""FastAPI app for login, queue edits, and log viewing."""

from __future__ import annotations

import html
import logging
import math
import os
import secrets
import threading
import time
from pathlib import Path
from typing import TypeVar, cast

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)

from ..config import (
    CONFIG_FILENAME,
    MAXIMUM_RETENTION_DAYS,
    MINIMUM_RETENTION_DAYS,
    ConfigError,
    PodcastConfig,
    load_config,
    read_retention_days,
    write_retention_days,
)
from ..cookie_file import (
    MAX_COOKIE_FILE_BYTES,
    CookieFileStatus,
    CookieHealth,
    cookie_health,
    describe_cookie_file,
)
from ..credentials import CREDENTIALS_FILENAME, load_ui_accounts, login_is_required
from ..human_time import format_clock_time, format_time_ago, format_time_until
from ..log_timezone import local_now
from ..media.sources import SourceName, is_channel_or_playlist
from ..media.urls import is_supported_media_url
from ..media.youtube import normalize_youtube_url
from ..notifications.apprise_client import (
    APPRISE_INFO_TYPE,
    AppriseNotifier,
    AppriseSettings,
    validate_server_url,
)
from ..schedule import next_scheduled_run
from ..state.activity_store import (
    NO_DOWNLOAD_LOG_MESSAGE,
    ActivityLogStore,
    activity_log_file_for,
)
from ..state.archive_store import ArchiveStore
from ..state.auth_store import AuthStore
from ..state.bypass_store import BypassStore
from ..state.notification_store import (
    NotificationStore,
    notification_settings_file_for,
)
from ..state.queue_store import QueueStore
from ..state.run_state_store import RunStateStore, run_state_file_for
from ..trigger import DownloadTrigger, in_process_download_trigger
from .account_auth import (
    LOGIN_STATE_LOCK,
    CredentialCheck,
    check_credentials,
    is_banned,
)
from .auth import client_ip, request_is_secure, security_headers
from .queue_actions import PauseOutcome, add_url_to_queue, set_source_paused
from .source_names import fallback_source_label, source_kind_label
from .templates import (
    render_help_page,
    render_login_page,
    render_queue_page,
    render_settings_page,
)

_logger = logging.getLogger("api")
_Dependency = TypeVar("_Dependency")

router = APIRouter()

LOGIN_CSRF_TTL_SECONDS = 10 * 60
# Most unused login-form tokens kept in memory. Each GET /login stores one, so
# without a cap anyone could grow this map without limit; past the cap the
# oldest token is dropped and that form simply asks to sign in again.
MAX_PENDING_LOGIN_CSRF_TOKENS = 1000
SESSION_COOKIE = "podcast_session"
# Session-record key holding that session's form CSRF token.
SESSION_CSRF_TOKEN_KEY = "csrf_token"
SESSION_MAX_AGE_SECONDS = 30 * 24 * 60 * 60
SESSIONS: dict[str, dict[str, float | str]] = {}
CSRF_TOKENS: dict[str, dict[str, float | str]] = {}  # login-form id -> token metadata
_SESSION_STATE_LOCK = threading.Lock()
_CSRF_STATE_LOCK = threading.RLock()

PROJECT_ROOT = Path(__file__).resolve().parents[3]
# In Docker, PODCAST_DATA_DIR=/data (set in docker-compose.yml). Locally, falls back to PROJECT_ROOT.
DATA_DIR = Path(os.environ.get("PODCAST_DATA_DIR", str(PROJECT_ROOT)))
try:
    CONFIG = load_config(DATA_DIR / CONFIG_FILENAME, DATA_DIR)
except ConfigError as exc:
    raise SystemExit(f"[api] Startup error: {exc}") from exc
SESSION_STATE_FILE = DATA_DIR / ".ui_sessions.json"
# Icons, the web manifest, and the service worker ship with the code rather
# than living in the mounted data directory, so this path follows the package.
STATIC_DIR = Path(__file__).resolve().parent / "static"
SERVICE_WORKER_SOURCE = (STATIC_DIR / "service-worker.js").read_text(encoding="utf-8")
COOKIE_FILE_PERMISSION_MODE = 0o600
NETSCAPE_COOKIE_HEADER = "# Netscape HTTP Cookie File"
# The upload and the reader share one limit, so a file the page accepts is
# always a file the settings page can describe.
MAX_COOKIE_UPLOAD_BYTES = MAX_COOKIE_FILE_BYTES


def _app_state_value(
    request: Request,
    name: str,
    fallback: _Dependency,
) -> _Dependency:
    """Return one injected application dependency or its direct-call fallback."""
    request_app = getattr(request, "app", None)
    app_state = getattr(request_app, "state", None)
    if app_state is None:
        return fallback
    return cast(_Dependency, getattr(app_state, name, fallback))


def _request_config(request: Request) -> PodcastConfig:
    """Return configuration attached by ``create_app()``."""
    return _app_state_value(request, "config", CONFIG)


def _queue_store(request: Request) -> QueueStore:
    """Return the injected queue store, falling back for direct helper tests."""
    fallback = QueueStore(CONFIG.urls_file, _logger)
    return _app_state_value(request, "queue_store", fallback)


def _archive_store(request: Request) -> ArchiveStore:
    """Return the injected archive store, falling back for direct helper tests."""
    fallback = ArchiveStore(CONFIG.downloaded_urls_file, _logger)
    return _app_state_value(request, "archive_store", fallback)


def _bypass_store(request: Request) -> BypassStore:
    """Return the injected bypass store, falling back for direct helper tests."""
    fallback = BypassStore(CONFIG.bypass_age_check_file, _logger)
    return _app_state_value(request, "bypass_store", fallback)


def _activity_store(request: Request) -> ActivityLogStore:
    """Return the injected concise activity-log store."""
    fallback = ActivityLogStore(activity_log_file_for(CONFIG.log_file))
    return _app_state_value(request, "activity_store", fallback)


def _notification_store(request: Request) -> NotificationStore:
    """Return the request-scoped Apprise settings store."""
    return _app_state_value(
        request,
        "notification_store",
        NotificationStore(notification_settings_file_for(DATA_DIR)),
    )


def _run_state_store(request: Request) -> RunStateStore:
    """Return the injected store holding the last full queue run."""
    return _app_state_value(
        request,
        "run_state_store",
        RunStateStore(run_state_file_for(DATA_DIR)),
    )


def _source_names(request: Request, source_urls: list[str]) -> dict[str, SourceName]:
    """Return the known names for these sources and look up the missing ones.

    The lookups run in the background (see ``source_names.py``), so this
    returns at once; a source looked up now shows its name on the next load.
    Without a resolver, as in tests, it returns no names.
    """
    resolver = _app_state_value(request, "source_name_resolver", None)
    if resolver is None:
        return {}
    resolver.request(source_urls)
    return resolver.read_names()


def _author_html(source_name: SourceName | None) -> str:
    """Return "by <channel>" for a playlist or video, or nothing."""
    if source_name is None or not source_name.author:
        return ""
    return f'<span class="q-author">by {html.escape(source_name.author)}</span>'


def _download_trigger(request: Request) -> DownloadTrigger:
    """Return the injected object that wakes the scheduler."""
    return _app_state_value(
        request,
        "download_trigger",
        in_process_download_trigger,
    )


def _configured_cookie_file(request: Request) -> Path:
    """Return the writable cookie path used by yt-dlp.

    ``load_config`` only records ``cookies_file`` when the file exists at app
    startup. The browser upload is allowed to create the first runtime cookie
    file, so it falls back to the standard data-directory location.
    """
    config = _request_config(request)
    if config.cookies_file is not None:
        return config.cookies_file
    return config.urls_file.parent / "cookies.txt"


def _normalize_uploaded_cookie_text(raw_cookie_file: bytes) -> str | None:
    """Decode and validate an uploaded Netscape cookies.txt file.

    Parameters
    ----------
    raw_cookie_file:
        The exact bytes received from the browser upload field.

    Returns
    -------
    str | None
        The UTF-8 text with Linux ``LF`` newlines when the file starts with the
        Netscape cookie header, otherwise ``None``.
    """
    try:
        uploaded_text = raw_cookie_file.decode("utf-8")
    except UnicodeDecodeError:
        return None

    # Browser uploads from Windows often contain CRLF. yt-dlp accepts LF, and
    # normalizing here makes hashes and diffs stable across operating systems.
    normalized_text = uploaded_text.replace("\r\n", "\n").replace("\r", "\n")
    first_line = normalized_text.split("\n", maxsplit=1)[0].strip()
    if first_line != NETSCAPE_COOKIE_HEADER:
        return None

    if normalized_text.endswith("\n"):
        return normalized_text
    return f"{normalized_text}\n"


def _write_cookie_file(cookie_file: Path, normalized_cookie_text: str) -> None:
    """Atomically replace the configured cookie file with owner-only access."""
    cookie_file.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = cookie_file.with_name(f".{cookie_file.name}.tmp")
    temporary_file.write_text(
        normalized_cookie_text,
        encoding="utf-8",
        newline="\n",
    )
    temporary_file.chmod(COOKIE_FILE_PERMISSION_MODE)
    temporary_file.replace(cookie_file)
    cookie_file.chmod(COOKIE_FILE_PERMISSION_MODE)


def _credentials_file() -> Path:
    return DATA_DIR / CREDENTIALS_FILENAME


def _config_file() -> Path:
    return DATA_DIR / CONFIG_FILENAME


def _login_is_required() -> bool:
    """Return whether ``.env`` defines accounts, so the pages need a sign-in."""
    return login_is_required(_credentials_file())


def _auth_store(request: Request | None = None) -> AuthStore:
    """Return injected authentication state or the production-path fallback."""
    fallback = AuthStore(
        session_file=SESSION_STATE_FILE,
        login_state_file=DATA_DIR / ".login_state.json",
    )
    if request is None:
        return fallback
    return _app_state_value(request, "auth_store", fallback)


def _sessions(request: Request | None = None) -> dict[str, dict[str, float | str]]:
    """Return the session map owned by this application instance."""
    if request is None:
        return SESSIONS
    return _app_state_value(request, "sessions", SESSIONS)


def _csrf_tokens(request: Request | None = None) -> dict[str, dict[str, float | str]]:
    """Return this application's pending login-form CSRF tokens.

    Signed-in sessions keep their token in the session record instead, so it
    survives a restart; see ``_get_csrf_token``.
    """
    if request is None:
        return CSRF_TOKENS
    return _app_state_value(request, "csrf_tokens", CSRF_TOKENS)


def _load_login_state(request: Request | None = None) -> dict:
    """Load client failure records through the locked authentication store."""
    return _auth_store(request).load_login_state()


def _security_headers(script_nonce: str | None = None) -> dict[str, str]:
    return security_headers(script_nonce)


def _cleanup_expired_sessions(request: Request | None = None) -> None:
    """Drop expired sessions, and the CSRF tokens inside them, from memory and disk."""
    with _SESSION_STATE_LOCK:
        sessions = _sessions(request)
        expired = [
            sid
            for sid, s in sessions.items()
            if _session_has_expired(s.get("created_at"))
        ]
        if not expired:
            return

        for sid in expired:
            sessions.pop(sid, None)
        _save_session_state(sessions, request)


def _cleanup_expired_login_csrf_tokens(
    request: Request | None = None,
) -> None:
    """Remove old login tokens so the in-memory map stays small."""
    _cleanup_expired_sessions(request)
    cutoff = time.time() - LOGIN_CSRF_TTL_SECONDS
    with _CSRF_STATE_LOCK:
        csrf_tokens = _csrf_tokens(request)
        expired_session_ids = [
            session_id
            for session_id, token_data in csrf_tokens.items()
            if str(token_data.get("kind", "")) == "login"
            and float(token_data.get("created_at", 0)) < cutoff
        ]
        for session_id in expired_session_ids:
            csrf_tokens.pop(session_id, None)


def _store_login_csrf_token(
    request: Request | None = None,
) -> tuple[str, str]:
    """Create and store a one-time login CSRF token."""
    _cleanup_expired_login_csrf_tokens(request)
    csrf_session_id = secrets.token_urlsafe(16)
    csrf_token = secrets.token_urlsafe(32)
    with _CSRF_STATE_LOCK:
        csrf_tokens = _csrf_tokens(request)
        pending_login_tokens = sorted(
            (float(token_data.get("created_at", 0)), session_id)
            for session_id, token_data in csrf_tokens.items()
            if str(token_data.get("kind", "")) == "login"
        )
        overflow_count = len(pending_login_tokens) - MAX_PENDING_LOGIN_CSRF_TOKENS + 1
        for _created_at, oldest_session_id in pending_login_tokens[
            : max(0, overflow_count)
        ]:
            csrf_tokens.pop(oldest_session_id, None)
        csrf_tokens[csrf_session_id] = {
            "token": csrf_token,
            "kind": "login",
            "created_at": time.time(),
        }
    return csrf_session_id, csrf_token


def _client_ip(request: Request) -> str:
    return client_ip(request, _request_config(request).trust_x_forwarded_for)


def _request_is_secure(request: Request) -> bool:
    return request_is_secure(
        request,
        _request_config(request).trust_x_forwarded_for,
    )


def _invalidate_session(
    session_id: str | None,
    request: Request | None = None,
) -> None:
    """Remove a session and its CSRF token."""
    if session_id:
        with _SESSION_STATE_LOCK:
            sessions = _sessions(request)
            sessions.pop(session_id, None)
            _save_session_state(sessions, request)


def _session_has_expired(created_at_raw: float | str | None) -> bool:
    """Return ``True`` when a session is older than the configured lifetime."""
    try:
        created_at = float(created_at_raw or 0)
    except (TypeError, ValueError):
        return True
    session_age_seconds = time.time() - created_at
    return not math.isfinite(created_at) or not (
        0 <= session_age_seconds <= SESSION_MAX_AGE_SECONDS
    )


def _load_session_state(
    request: Request | None = None,
) -> dict[str, dict[str, float | str]]:
    return _auth_store(request).load_sessions(SESSION_MAX_AGE_SECONDS)


def _save_session_state(
    state: dict[str, dict[str, float | str]],
    request: Request | None = None,
) -> None:
    _auth_store(request).save_sessions(state)


SESSIONS = _load_session_state()


def _require_login(request: Request) -> RedirectResponse | None:
    """Check the current session and redirect to login when it has expired."""
    session_id = request.cookies.get(SESSION_COOKIE)
    session = _sessions(request).get(session_id)
    if not session:
        return RedirectResponse(url="/login", status_code=302)

    if _session_has_expired(session.get("created_at")):
        _invalidate_session(session_id, request)
        return RedirectResponse(url="/login", status_code=302)

    return None


def _has_valid_session(request: Request) -> bool:
    """Return whether the request carries an active remembered session.

    Public entry pages such as ``/`` and ``/login`` use this check to send an
    already-authenticated browser straight to the queue at ``/``.
    """
    return _require_login(request) is None


def _get_csrf_token(session_id: str, request: Request | None = None) -> str:
    """Return the CSRF token for a session, creating and saving one if needed.

    The token is stored in the session record, which ``.ui_sessions.json``
    keeps across restarts. A page opened before a restart can therefore still
    submit its forms afterwards instead of failing with a 403.
    """
    with _SESSION_STATE_LOCK:
        sessions = _sessions(request)
        session = sessions.get(session_id)
        if session is None:
            return ""
        token = str(session.get(SESSION_CSRF_TOKEN_KEY, ""))
        if not token:
            # Sessions saved before tokens were persisted get one on first use.
            token = secrets.token_urlsafe(32)
            session[SESSION_CSRF_TOKEN_KEY] = token
            _save_session_state(sessions, request)
        return token


def _verify_csrf_token(request: Request, csrf_token: str) -> bool:
    """Check that the submitted CSRF token matches the stored session token."""
    session_id = request.cookies.get(SESSION_COOKIE)
    with _SESSION_STATE_LOCK:
        session = _sessions(request).get(session_id) or {}
        expected = str(session.get(SESSION_CSRF_TOKEN_KEY, ""))
    if not expected:
        return False
    # Bytes, not str: compare_digest raises TypeError on non-ASCII text,
    # which would turn a forged token into a 500 instead of a 403.
    return secrets.compare_digest(csrf_token.encode(), expected.encode())


def _set_session_cookie(
    response: RedirectResponse, request: Request, session_id: str
) -> None:
    """Set the session cookie with an explicit lifetime and HTTPS when possible."""
    response.set_cookie(
        SESSION_COOKIE,
        session_id,
        httponly=True,
        samesite="lax",
        max_age=SESSION_MAX_AGE_SECONDS,
        secure=_request_is_secure(request),
    )


def _delete_session_cookie(response: RedirectResponse) -> None:
    """Delete the session cookie during logout."""
    response.delete_cookie(SESSION_COOKIE)


# Shown by both status cells before anything has happened.
NOTHING_YET_LABEL = "None yet"


def _last_run_label(run_state_store: RunStateStore) -> str:
    """Return when the queue last ran, with its age in plain words.

    Parameters
    ----------
    run_state_store:
        Store holding the scheduler's record of the last full queue pass.

    Returns
    -------
    str
        Something like ``2026-09-01 06:05 - 7 hours ago (scheduled)``, or a
        running-now line, or a short empty-state label before the first run.
    """
    run_state = run_state_store.load()
    now = local_now()

    if run_state.is_running and run_state.started_at is not None:
        started_ago = format_time_ago(run_state.started_at, now)
        return f"Running now - started {started_ago}"

    if run_state.finished_at is None:
        return NOTHING_YET_LABEL

    finished_at_text = format_clock_time(run_state.finished_at)
    finished_ago = format_time_ago(run_state.finished_at, now)
    return f"{finished_at_text} - {finished_ago} ({run_state.kind})"


def _next_run_label(config: PodcastConfig) -> str:
    """Return the next scheduled run time and how far away it is.

    The schedule is a calendar rule, so this answer needs no saved state: it is
    the same whether or not the scheduler thread is running in this process.

    Parameters
    ----------
    config:
        Runtime configuration holding the run hour and the day interval.

    Returns
    -------
    str
        Something like ``2026-09-03 06:00 - in 41 hours``.
    """
    now = local_now()
    next_run = next_scheduled_run(
        now,
        run_hour=config.scheduled_run_hour,
        interval_days=config.scheduled_run_interval_days,
    )
    return f"{format_clock_time(next_run)} - {format_time_until(next_run, now)}"


# One activity line looks like "[2026-08-19 15:51] Downloaded: creator - ep.mp3".
# The status row shows the episode name, so the timestamp is discarded and the
# ".mp3" suffix is trimmed off the saved file name.
DOWNLOADED_EVENT_PREFIX = "Downloaded: "
DOWNLOADED_FILE_SUFFIX = ".mp3"
# How far back to look for the most recent finished download. A run that only
# fails can push completions out of this window, in which case the row reads
# "None yet" rather than showing a stale name.
DOWNLOADED_EVENT_SEARCH_LINES = 400
# Episode names can run very long. Anything past this many characters is cut
# and replaced with an ellipsis so the status row stays on one line.
LAST_DOWNLOAD_NAME_MAX_CHARS = 70


def _last_download_label(activity_store: ActivityLogStore) -> str:
    """Return the name of the most recent download, for the status row.

    Parameters
    ----------
    activity_store:
        Store for the concise browser activity log.

    Returns
    -------
    str
        Episode name from the newest ``Downloaded:`` event, without the ".mp3"
        suffix and shortened when very long, or a short empty-state label when
        no completed download is in the recent window.
    """
    recent_activity = activity_store.read_tail(
        DOWNLOADED_EVENT_SEARCH_LINES,
        empty_message="",
    )
    for line in reversed(recent_activity.splitlines()):
        _timestamp, separator, message = line.partition("] ")
        if not separator or not message.startswith(DOWNLOADED_EVENT_PREFIX):
            continue
        # "Downloaded: creator - ep.mp3" -> "creator - ep"
        name = message[len(DOWNLOADED_EVENT_PREFIX) :].strip()
        name = name.removesuffix(DOWNLOADED_FILE_SUFFIX)
        if not name:
            continue
        if len(name) > LAST_DOWNLOAD_NAME_MAX_CHARS:
            name = name[: LAST_DOWNLOAD_NAME_MAX_CHARS - 1].rstrip() + "\u2026"
        return name
    return NOTHING_YET_LABEL


@router.get("/help", response_class=HTMLResponse)
def help_page() -> HTMLResponse:
    """Return the public usage guide rendered by the template module."""
    return render_help_page(_security_headers)


@router.get("/sw.js")
def service_worker() -> Response:
    """Serve the service worker from the site root.

    A service worker can only control pages at or below its own address, so
    this file cannot be served from `/static/` like the icons are. Served from
    `/static/service-worker.js` it would control nothing but `/static/`, and
    the browser would never offer to install the site.

    The route is deliberately public. Browsers fetch both this file and the web
    manifest without sending the session cookie, so requiring a login here
    would break installation for a signed-in user.

    Returns
    -------
    fastapi.responses.Response
        JavaScript source for the worker registered by every page.
    """
    return Response(
        content=SERVICE_WORKER_SOURCE,
        media_type="text/javascript",
        headers={
            # Browsers re-check the worker on navigation. `no-cache` still
            # allows storing it, but forces revalidation, so a redeploy is
            # picked up instead of being pinned by a proxy or Cloudflare.
            "Cache-Control": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _start_session(request: Request) -> RedirectResponse:
    """Create a remembered session and redirect to the queue with its cookie."""
    session_id = secrets.token_urlsafe(32)
    with _SESSION_STATE_LOCK:
        sessions = _sessions(request)
        sessions[session_id] = {
            "created_at": time.time(),
            SESSION_CSRF_TOKEN_KEY: secrets.token_urlsafe(32),
        }
        _save_session_state(sessions, request)
    response = RedirectResponse(url="/", status_code=302)
    _set_session_cookie(response, request, session_id)
    return response


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request) -> Response:
    """Render the login form and show any login error state.

    With login off, there is nothing to ask for: the browser gets a session
    straight away and goes to the queue. The session still exists because the
    forms' CSRF tokens live in it.
    """
    if _has_valid_session(request):
        return RedirectResponse(url="/", status_code=302)
    if not _login_is_required():
        return _start_session(request)

    raw_message = request.query_params.get("msg", "")
    message_map = {
        "csrf": ("msg-err", "Your login form expired. Try again."),
        "banned": ("msg-err", "Too many failed attempts. Try again later."),
        "bad_credentials": ("msg-err", "Invalid username or password."),
        "unconfigured": (
            "msg-err",
            "No valid account. Fix UI_USERNAME and UI_PASSWORD in .env and restart.",
        ),
        "request": ("msg-err", "Invalid request."),
    }
    message_class, message_text = message_map.get(raw_message, ("", ""))
    safe_message_text = html.escape(message_text)

    with LOGIN_STATE_LOCK:
        banned, banned_until = is_banned(
            _load_login_state(request), _client_ip(request)
        )
    if banned:
        remaining = int(banned_until - time.time())
        message_class = "msg-err"
        safe_message_text = html.escape(
            f"Too many failed attempts. Try again in {remaining} seconds."
        )

    csrf_session_id, csrf_token = _store_login_csrf_token(request)
    safe_token = html.escape(csrf_token)
    safe_csrf_session = html.escape(csrf_session_id)
    script_nonce = secrets.token_urlsafe(16)
    message_html = ""
    if message_class and safe_message_text:
        message_html = f'<div class="{message_class}">{safe_message_text}</div>'

    return render_login_page(
        message_html=message_html,
        safe_csrf_session=safe_csrf_session,
        safe_token=safe_token,
        script_nonce=script_nonce,
        headers=_security_headers(script_nonce),
    )


@router.post("/login")
def login_action(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(...),
    csrf_session: str = Form(...),
) -> RedirectResponse:
    """Validate a login attempt and start a remembered browser session.

    Parameters
    ----------
    request:
        Current FastAPI request carrying application dependencies and client
        network information.
    username:
        Account name submitted by the browser, compared against the value
        stored in ``.ui_credentials.json``.
    password:
        Plain-text password submitted by the browser.
    csrf_token:
        One-time Cross-Site Request Forgery token from the login form.
    csrf_session:
        Identifier used to find the server-side login token.

    Returns
    -------
    RedirectResponse
        Redirect to the queue after success or to a login status after failure.
    """
    # Validate the CSRF token before reading password state or updating bans.
    with _CSRF_STATE_LOCK:
        token_data = _csrf_tokens(request).pop(csrf_session, {})
    expected_csrf = str(token_data.get("token", ""))
    issued_at = float(token_data.get("created_at", 0) or 0)
    token_age_seconds = time.time() - issued_at
    if (
        not expected_csrf
        or token_age_seconds > LOGIN_CSRF_TTL_SECONDS
        or not secrets.compare_digest(csrf_token.encode(), expected_csrf.encode())
    ):
        return RedirectResponse(url="/login?msg=csrf", status_code=303)

    # account_auth.check_credentials owns the ban ledger, the constant-time
    # name comparison, and the decoy password hash. The JSON API in
    # api_routes.py calls the same function, so neither door can end up with
    # weaker rules than the other. Its outcome values are this page's message
    # keys, which is why the failure branch can pass one straight through.
    outcome = check_credentials(
        username,
        password,
        load_accounts=lambda: load_ui_accounts(_credentials_file()),
        auth_store=_auth_store(request),
        client_address=_client_ip(request),
    )
    if outcome is not CredentialCheck.ACCEPTED:
        return RedirectResponse(url=f"/login?msg={outcome}", status_code=303)

    return _start_session(request)


@router.post("/logout")
def logout(
    request: Request,
    csrf_token: str = Form(...),
) -> RedirectResponse:
    if not _verify_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")
    session_id = request.cookies.get(SESSION_COOKIE)
    _invalidate_session(session_id, request)
    response = RedirectResponse(url="/login", status_code=302)
    _delete_session_cookie(response)
    return response


_MSG_DISPLAY: dict[str, tuple[str, str]] = {
    "added": ("msg-ok", "Source added to the queue."),
    "removed": ("msg-ok", "Source removed from the queue."),
    "duplicate": ("msg-warn", "This source is already in the queue."),
    "downloaded": ("msg-warn", "This source has already been downloaded."),
    "notfound": ("msg-warn", "That source is no longer in the queue."),
    "paused": (
        "msg-ok",
        "Source paused. It stays in the Paused list until you resume it.",
    ),
    "resumed": ("msg-ok", "Source resumed. The next run checks it again."),
    "pause_single_video": (
        "msg-warn",
        "Only channels and playlists can be paused. Delete a single video instead.",
    ),
    "paused_source": (
        "msg-warn",
        "This source is already in the queue, paused. Resume it in the Paused list.",
    ),
    "invalid": ("msg-err", "Invalid URL. Enter an http(s) media URL."),
    "error": ("msg-err", "Could not add that source."),
    "cookies_updated": ("msg-ok", "YouTube access file updated."),
    "cookies_invalid": (
        "msg-err",
        "Invalid cookies.txt. Upload a Netscape-format file.",
    ),
    "cookies_error": ("msg-err", "Could not update cookies.txt."),
    "notifications_saved": ("msg-ok", "Notification settings saved."),
    "notifications_invalid": (
        "msg-err",
        "Check the Apprise notify URL. It must start with http:// or https://",
    ),
    "notifications_error": ("msg-err", "Could not save notification settings."),
    "run_started": ("msg-ok", "Queue run started. Watch the activity log below."),
    "source_run_started": (
        "msg-ok",
        "Source run requested. Watch the activity log below.",
    ),
    "run_already_running": ("msg-warn", "A queue run is already in progress."),
    "retention_saved": ("msg-ok", "Retention saved. The next run uses it."),
    "retention_invalid": (
        "msg-err",
        f"Enter a whole number of days from {MINIMUM_RETENTION_DAYS} to "
        f"{MAXIMUM_RETENTION_DAYS}.",
    ),
    "retention_error": ("msg-err", "Could not save the retention setting."),
}


def _source_row_html(
    url: str,
    source_name: SourceName | None,
    safe_token: str,
    *,
    actions: tuple[tuple[str, str, str], ...],
    paused: bool = False,
) -> str:
    """Return one source row: its name, its kind, and one form per action.

    Parameters
    ----------
    url:
        Normalized source URL.
    source_name:
        Looked-up channel, playlist, or video name; ``None`` shows a label
        made from the URL until the lookup finishes.
    safe_token:
        HTML-escaped CSRF token for the row's forms.
    actions:
        ``(form action path, button class, button text)`` per button, in
        display order.
    paused:
        True to draw the row dimmed, as a paused source.
    """
    safe_url = html.escape(url)
    label = source_name.name if source_name else fallback_source_label(url)
    buttons = "".join(
        f'<form method="post" action="{action}">'
        f'<input type="hidden" name="csrf_token" value="{safe_token}" />'
        f'<input type="hidden" name="url" value="{safe_url}" />'
        f'<button type="submit" class="{button_class}">{text}</button>'
        f"</form>"
        for action, button_class, text in actions
    )
    row_class = "q-item q-item--paused" if paused else "q-item"
    return (
        f'<li class="{row_class}"><span class="q-dot"></span>'
        f'<div class="q-main">'
        f'<a class="q-name" href="{safe_url}" title="{safe_url}"'
        f' target="_blank" rel="noopener noreferrer">{html.escape(label)}</a>'
        f"{_author_html(source_name)}"
        f'<span class="q-kind">{source_kind_label(url)}</span>'
        f"</div>"
        f'<div class="q-actions">{buttons}</div></li>'
    )


def _active_row_actions(url: str) -> tuple[tuple[str, str, str], ...]:
    """Return the buttons for one active source row.

    Only a channel or playlist gets **Pause**: it brings new episodes on every
    run. A single video leaves the queue once it downloads.
    """
    run = ("/run-source", "btn-run-source", "Run now")
    pause = ("/pause-url", "btn-pause", "Pause")
    delete = ("/remove-url", "btn-remove", "Delete")
    if is_channel_or_playlist(url):
        return (run, pause, delete)
    return (run, delete)


@router.get("/", response_class=HTMLResponse)
def queue_page(request: Request, msg: str = "") -> HTMLResponse:
    """Render the authenticated queue, controls, and activity status.

    This is the site root, so the address a person types or bookmarks is the
    page they came for. A browser without a valid session is sent to ``/login``
    and returns here after signing in.

    Parameters
    ----------
    request:
        Current FastAPI request with session and application dependencies.
    msg:
        Optional known status key displayed above the queue.

    Returns
    -------
    HTMLResponse
        Queue page, or a login redirect when the session is invalid.
    """
    redirect = _require_login(request)
    if redirect:
        return redirect

    session_id = request.cookies.get(SESSION_COOKIE, "")
    csrf_token = _get_csrf_token(session_id, request)
    safe_token = html.escape(csrf_token)
    script_nonce = secrets.token_urlsafe(16)

    # Only render the message keys this page knows about.
    msg_html = ""
    if msg in _MSG_DISPLAY:
        css_class, display_text = _MSG_DISPLAY[msg]
        msg_html = f'<div class="{css_class}">{html.escape(display_text)}</div>'

    config = _request_config(request)
    if config.min_channel_video_age_hours > 0:
        bypass_label = html.escape(
            "Run now (skip the wait or download a full playlist)"
        )
    else:
        bypass_label = html.escape("Run now (download a full playlist)")
    bypass_row_html = f"""
        <div class="bypass-row">
          <label>
            <input type="checkbox" name="skip_age_check" value="1" />
            {bypass_label}
          </label>
        </div>
        """

    queue_store = _queue_store(request)
    queue_urls = queue_store.load_normalized_urls()
    paused_urls = queue_store.load_paused_urls()
    source_names = _source_names(request, queue_urls + paused_urls)

    if queue_urls:
        items = "".join(
            _source_row_html(
                url,
                source_names.get(url),
                safe_token,
                actions=_active_row_actions(url),
            )
            for url in queue_urls
        )
        queue_html = f'<ul class="q-list">{items}</ul>'
    elif paused_urls:
        queue_html = '<p class="empty">Every source is paused.</p>'
    else:
        queue_html = '<p class="empty">No sources are being monitored.</p>'

    paused_html = ""
    if paused_urls:
        paused_items = "".join(
            _source_row_html(
                url,
                source_names.get(url),
                safe_token,
                actions=(
                    ("/resume-url", "btn-run-source", "Resume"),
                    ("/remove-url", "btn-remove", "Delete"),
                ),
                paused=True,
            )
            for url in paused_urls
        )
        paused_html = (
            '<div class="card-row paused-head">'
            '<span class="card-label" style="margin:0">Paused</span>'
            f'<span class="badge">{len(paused_urls)}</span></div>'
            f'<ul class="q-list">{paused_items}</ul>'
        )

    count = len(queue_urls)
    activity_store = _activity_store(request)
    last_download = html.escape(_last_download_label(activity_store))
    last_run = html.escape(_last_run_label(_run_state_store(request)))
    next_run = html.escape(_next_run_label(config))

    return render_queue_page(
        bypass_row_html=bypass_row_html,
        count=count,
        last_download=last_download,
        last_run=last_run,
        next_run=next_run,
        msg_html=msg_html,
        queue_html=queue_html,
        paused_html=paused_html,
        safe_token=safe_token,
        show_logout=_login_is_required(),
        script_nonce=script_nonce,
        headers=_security_headers(script_nonce),
    )


NO_COOKIE_FILE_LABEL = "No cookie file yet. Downloads run without a YouTube sign-in."


def _cookie_summary_line(status: CookieFileStatus, cookie_file: Path) -> str:
    """Return the plain description of the cookie file in use.

    Parameters
    ----------
    status:
        What was read from the cookie file.
    cookie_file:
        Path the downloader would hand to ``yt-dlp``.
    """
    if not status.exists:
        return NO_COOKIE_FILE_LABEL

    cookie_word = "cookie" if status.cookie_count == 1 else "cookies"
    parts = [cookie_file.name, f"{status.cookie_count} {cookie_word}"]
    if status.updated_at is not None:
        # yt-dlp rewrites the cookie jar on every download that uses it, so
        # this timestamp tracks the last download, not the last upload.
        parts.append(f"last written {format_clock_time(status.updated_at)}")
    return " - ".join(parts)


def _cookie_expiry_line(
    status: CookieFileStatus,
    warning_days: int,
) -> tuple[str, str]:
    """Return the sign-in expiry sentence and the tone to show it in.

    The judgement belongs to ``cookie_file.cookie_health``, which the after-run
    alert also uses, so the page and the notification cannot disagree about
    when a file is running out. Only the wording is chosen here.

    The date comes from the file itself. It is when the browser would have
    stopped sending the cookie, so it is an upper bound: YouTube can invalidate
    a sign-in earlier. The wording says "stop working by" for that reason.

    Parameters
    ----------
    status:
        What was read from the cookie file.
    warning_days:
        How many days before expiry to start warning, from ``config.toml``.

    Returns
    -------
    tuple[str, str]
        The sentence, and one of ``""``, ``"warn"``, or ``"err"`` for how
        urgent it is. An empty sentence means there is nothing to show.
    """
    now = local_now()
    health = cookie_health(status, now, warning_days)
    if health is CookieHealth.ABSENT:
        return "", ""
    if health is CookieHealth.NO_LOGIN_COOKIES:
        return (
            "This file has no YouTube sign-in cookies, so it will not get past "
            "an age check or a sign-in prompt.",
            "warn",
        )
    if health is CookieHealth.NO_EXPIRY_DATE:
        return (
            "The sign-in cookies in this file carry no expiry date, so they "
            "only last as long as YouTube honours them.",
            "",
        )

    expiry = status.earliest_login_expiry
    assert expiry is not None  # Every remaining state has a date.
    expiry_text = format_clock_time(expiry)
    if health is CookieHealth.EXPIRED:
        age = format_time_ago(expiry, now)
        return f"Sign-in expired on {expiry_text}, {age}. Upload a fresh export.", "err"

    sentence = (
        f"Sign-in stops working by {expiry_text}, {format_time_until(expiry, now)}."
    )
    if health is CookieHealth.EXPIRING_SOON:
        return f"{sentence} Export a new file soon.", "warn"
    return sentence, ""


@router.get("/settings", response_class=HTMLResponse)
def settings(request: Request, msg: str = "") -> HTMLResponse:
    """Render the settings page for cookies and error notifications.

    Parameters
    ----------
    request:
        Current request with the session and the settings store.
    msg:
        Optional known status key displayed at the top of the page.

    Returns
    -------
    HTMLResponse
        Settings page, or a login redirect when the session is invalid.
    """
    redirect = _require_login(request)
    if redirect:
        return redirect

    session_id = request.cookies.get(SESSION_COOKIE, "")
    safe_token = html.escape(_get_csrf_token(session_id, request))
    script_nonce = secrets.token_urlsafe(16)

    msg_html = ""
    if msg in _MSG_DISPLAY:
        css_class, display_text = _MSG_DISPLAY[msg]
        msg_html = f'<div class="{css_class}">{html.escape(display_text)}</div>'

    config = _request_config(request)
    cookie_file = _configured_cookie_file(request)
    cookie_status = describe_cookie_file(cookie_file)
    cookie_expiry, cookie_expiry_tone = _cookie_expiry_line(
        cookie_status, config.cookie_expiry_warning_days
    )

    # Read the file, not the startup copy: a value saved here applies to the
    # next run without a restart, so the page must show it straight away.
    try:
        retention_days = read_retention_days(_config_file())
    except ConfigError:
        retention_days = config.retention_days

    notification_settings = _notification_store(request).load()
    return render_settings_page(
        safe_token=safe_token,
        show_logout=_login_is_required(),
        retention_days=retention_days,
        safe_cookie_summary=html.escape(
            _cookie_summary_line(cookie_status, cookie_file)
        ),
        safe_cookie_expiry=html.escape(cookie_expiry),
        cookie_expiry_tone=cookie_expiry_tone,
        safe_server_url=html.escape(notification_settings.server_url, quote=True),
        safe_notification_urls=html.escape(
            notification_settings.notification_urls,
            quote=True,
        ),
        safe_tag=html.escape(notification_settings.tag, quote=True),
        notifications_enabled=notification_settings.enabled,
        msg_html=msg_html,
        script_nonce=script_nonce,
        headers=_security_headers(script_nonce),
    )


@router.post("/upload-cookies")
def upload_cookies_form(
    request: Request,
    csrf_token: str = Form(...),
    cookie_file: UploadFile = File(...),
) -> RedirectResponse:
    """Replace the runtime yt-dlp cookies.txt file from an authenticated upload."""
    redirect = _require_login(request)
    if redirect:
        return redirect

    if not _verify_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    # A plain def runs in the thread pool, so the session and file writes
    # below do not stall the event loop. The middleware already refused a
    # declared body far past the limit; reading one byte past it here still
    # catches a body sent without a declared length.
    raw_cookie_file = cookie_file.file.read(MAX_COOKIE_UPLOAD_BYTES + 1)
    if len(raw_cookie_file) > MAX_COOKIE_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Cookie file is too large")
    normalized_cookie_text = _normalize_uploaded_cookie_text(raw_cookie_file)
    if normalized_cookie_text is None:
        return RedirectResponse(url="/settings?msg=cookies_invalid", status_code=303)

    try:
        _write_cookie_file(_configured_cookie_file(request), normalized_cookie_text)
    except OSError:
        _logger.exception("Could not update cookies file")
        return RedirectResponse(url="/settings?msg=cookies_error", status_code=303)

    return RedirectResponse(url="/settings?msg=cookies_updated", status_code=303)


@router.post("/save-notifications")
def save_notifications_form(
    request: Request,
    csrf_token: str = Form(...),
    server_url: str = Form(""),
    notification_urls: str = Form(""),
    tag: str = Form(""),
    enabled: str = Form(""),
) -> RedirectResponse:
    """Save the Apprise error-notification settings from the settings page.

    Parameters
    ----------
    request:
        Current request carrying the session and the settings store.
    csrf_token:
        Token issued with the page that submitted this form.
    server_url:
        Apprise notify endpoint, for example ``http://apprise:8000/notify/key``.
    notification_urls:
        Optional comma-separated Apprise destinations for stateless mode.
    tag:
        Optional Apprise tag limiting which configured destinations fire.
    enabled:
        Present and non-empty when the enable checkbox was ticked.

    Returns
    -------
    RedirectResponse
        Back to the settings page with a status message.
    """
    redirect = _require_login(request)
    if redirect:
        return redirect

    if not _verify_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    is_enabled = bool(enabled)
    # An endpoint is only required once notifications are switched on, so the
    # settings can be cleared and saved without tripping validation.
    if is_enabled and validate_server_url(server_url):
        return RedirectResponse(
            url="/settings?msg=notifications_invalid", status_code=303
        )

    settings = AppriseSettings(
        enabled=is_enabled,
        server_url=server_url.strip(),
        notification_urls=notification_urls.strip(),
        tag=tag.strip(),
    )
    try:
        _notification_store(request).save(settings)
    except OSError:
        _logger.exception("Could not save notification settings")
        return RedirectResponse(
            url="/settings?msg=notifications_error", status_code=303
        )

    return RedirectResponse(url="/settings?msg=notifications_saved", status_code=303)


@router.post("/save-retention")
def save_retention_form(
    request: Request,
    csrf_token: str = Form(...),
    retention_days: str = Form(""),
) -> RedirectResponse:
    """Save how many days channel episodes are kept, from the settings page.

    Parameters
    ----------
    request:
        Current request carrying the session.
    csrf_token:
        Token issued with the page that submitted this form.
    retention_days:
        Whole number of days as typed, from ``MINIMUM_RETENTION_DAYS`` to
        ``MAXIMUM_RETENTION_DAYS``.

    Returns
    -------
    RedirectResponse
        Back to the settings page with a status message.
    """
    redirect = _require_login(request)
    if redirect:
        return redirect

    if not _verify_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    try:
        write_retention_days(_config_file(), int(retention_days.strip()))
    except (ValueError, ConfigError):
        return RedirectResponse(url="/settings?msg=retention_invalid", status_code=303)
    except OSError:
        _logger.exception("Could not save retention_days")
        return RedirectResponse(url="/settings?msg=retention_error", status_code=303)

    return RedirectResponse(url="/settings?msg=retention_saved", status_code=303)


@router.post("/test-notification")
def test_notification(
    request: Request,
    csrf_token: str = Form(...),
    server_url: str = Form(""),
    notification_urls: str = Form(""),
    tag: str = Form(""),
) -> Response:
    """Send a test notification using the values currently in the form.

    The form values are used rather than the saved ones so the endpoint can be
    tried before it is saved.

    Returns
    -------
    Response
        JSON with ``ok`` and a ``detail`` string the page shows beside the
        button. Always HTTP 200 when authorized, because a refused Apprise
        request is a result to display, not a web-app error.
    """
    if not _has_valid_session(request):
        return JSONResponse(
            {"ok": False, "detail": "Session expired. Sign in again."},
            status_code=401,
        )

    if not _verify_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    url_problem = validate_server_url(server_url)
    if url_problem:
        return JSONResponse({"ok": False, "detail": url_problem})

    # `enabled` is forced on: pressing Test is the intent to send, whether or
    # not notifications are switched on for real downloads yet.
    notifier = AppriseNotifier(
        AppriseSettings(
            enabled=True,
            server_url=server_url.strip(),
            notification_urls=notification_urls.strip(),
            tag=tag.strip(),
        ),
        _logger,
    )
    result = notifier.send(
        "Podcast Downloader test",
        "Apprise is reachable. Download failures will arrive here.",
        notification_type=APPRISE_INFO_TYPE,
    )
    return JSONResponse({"ok": result.ok, "detail": result.detail})


_LOG_SOURCES = frozenset({"activity", "download"})


@router.get("/logs")
def view_logs(request: Request, source: str = "activity") -> Response:
    """Return a tail of ``activity.log`` or ``download.log`` as plain text.

    This endpoint is polled by the queue page's auto-refresh rather than opened
    by the browser directly, so an expired session answers ``401`` instead of
    redirecting. A redirect would be followed by ``fetch`` and hand the script
    the login page's HTML, which it would then render as log lines.
    """
    if _require_login(request) is not None:
        return Response(
            content="Session expired.",
            media_type="text/plain",
            status_code=401,
            headers=_security_headers(),
        )

    log_source = source if source in _LOG_SOURCES else "activity"
    error_message = (
        "Could not read download log."
        if log_source == "download"
        else "Could not read activity log."
    )

    try:
        if log_source == "download":
            config = _request_config(request)
            tail = ActivityLogStore(config.log_file).read_tail(
                empty_message=NO_DOWNLOAD_LOG_MESSAGE
            )
        else:
            tail = _activity_store(request).read_tail()
        return Response(
            content=tail, media_type="text/plain", headers=_security_headers()
        )
    except Exception:
        return Response(
            content=error_message,
            media_type="text/plain",
            headers=_security_headers(),
        )


@router.post("/run-now")
def run_now_form(
    request: Request,
    csrf_token: str = Form(...),
) -> RedirectResponse:
    """Start the same whole-queue run the schedule performs, right now.

    The button exists so a new source does not have to wait for the next
    scheduled time. It does not move the schedule: the next automatic run stays
    at its fixed calendar time.

    Parameters
    ----------
    request:
        Current FastAPI request with session and application dependencies.
    csrf_token:
        Cross-Site Request Forgery token tied to the remembered session.

    Returns
    -------
    RedirectResponse
        Queue-page redirect saying whether the run was started.
    """
    redirect = _require_login(request)
    if redirect:
        return redirect

    if not _verify_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    # Two runs over the same queue would fight over the same state files, so a
    # second request while one is in progress is refused rather than queued.
    if _run_state_store(request).load().is_running:
        return RedirectResponse(url="/?msg=run_already_running", status_code=303)

    _download_trigger(request).queue_full_queue_run()
    return RedirectResponse(url="/?msg=run_started", status_code=303)


@router.post("/add-url")
def add_url_form(
    request: Request,
    url: str = Form(...),
    csrf_token: str = Form(...),
    skip_age_check: str = Form(default=""),
) -> RedirectResponse:
    """Add one validated URL and request its applicable scheduler workflow.

    Parameters
    ----------
    request:
        Current FastAPI request with session and application dependencies.
    url:
        Candidate direct video, YouTube channel, or YouTube playlist URL.
    csrf_token:
        Cross-Site Request Forgery token tied to the remembered session.
    skip_age_check:
        Non-empty when the browser requests immediate direct-video or full
        playlist processing.

    Returns
    -------
    RedirectResponse
        Queue-page redirect with the mutation outcome in its message key.
    """
    redirect = _require_login(request)
    if redirect:
        return redirect

    if not _verify_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    # add_url_to_queue holds the validation, normalization, duplicate, and
    # scheduler rules, shared with the JSON API in api_routes.py so both entry
    # points behave identically. Its outcome values are the queue page's
    # message keys.
    result = add_url_to_queue(
        url,
        skip_age_check=bool(skip_age_check),
        queue_store=_queue_store(request),
        archive_store=_archive_store(request),
        bypass_store=_bypass_store(request),
        download_trigger=_download_trigger(request),
    )

    return RedirectResponse(url=f"/?msg={result.outcome}", status_code=303)


@router.post("/remove-url")
def remove_url_form(
    request: Request,
    url: str = Form(...),
    csrf_token: str = Form(...),
) -> RedirectResponse:
    """Remove one monitored URL from the queue."""
    redirect = _require_login(request)
    if redirect:
        return redirect

    if not _verify_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    if not is_supported_media_url(url):
        return RedirectResponse(url="/?msg=invalid", status_code=303)

    removed = _queue_store(request).remove_url(url)
    if not removed:
        return RedirectResponse(url="/?msg=notfound", status_code=303)

    normalized_url = normalize_youtube_url(url.strip())
    resolver = _app_state_value(request, "source_name_resolver", None)
    if resolver is not None:
        resolver.name_store.forget([url, normalized_url])
    try:
        _activity_store(request).write_event(f"{normalized_url} URL has been deleted")
    except OSError as exc:
        # The queue deletion has already succeeded. A logging problem should
        # not turn that completed action into a misleading browser error.
        _logger.warning("Could not record deleted source in activity log: %s", exc)
    return RedirectResponse(url="/?msg=removed", status_code=303)


def _pause_or_resume(
    request: Request, url: str, csrf_token: str, *, pause: bool
) -> RedirectResponse:
    """Pause or resume one source from a queue-page form."""
    redirect = _require_login(request)
    if redirect:
        return redirect

    if not _verify_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    if not is_supported_media_url(url):
        return RedirectResponse(url="/?msg=invalid", status_code=303)

    outcome: PauseOutcome = set_source_paused(
        url,
        pause=pause,
        queue_store=_queue_store(request),
        activity_store=_activity_store(request),
    )
    return RedirectResponse(url=f"/?msg={outcome}", status_code=303)


@router.post("/pause-url")
def pause_url_form(
    request: Request,
    url: str = Form(...),
    csrf_token: str = Form(...),
) -> RedirectResponse:
    """Stop downloading one source without deleting it."""
    return _pause_or_resume(request, url, csrf_token, pause=True)


@router.post("/resume-url")
def resume_url_form(
    request: Request,
    url: str = Form(...),
    csrf_token: str = Form(...),
) -> RedirectResponse:
    """Put one paused source back into the runs."""
    return _pause_or_resume(request, url, csrf_token, pause=False)


@router.post("/run-source")
def run_source_form(
    request: Request,
    url: str = Form(...),
    csrf_token: str = Form(...),
) -> RedirectResponse:
    """Request immediate processing for one source still in the queue."""
    redirect = _require_login(request)
    if redirect:
        return redirect

    if not _verify_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    if not is_supported_media_url(url):
        return RedirectResponse(url="/?msg=invalid", status_code=303)

    normalized_url = normalize_youtube_url(url.strip())
    if normalized_url not in _queue_store(request).load_normalized_urls():
        return RedirectResponse(url="/?msg=notfound", status_code=303)

    _download_trigger(request).queue_source_download(normalized_url)
    return RedirectResponse(url="/?msg=source_run_started", status_code=303)
