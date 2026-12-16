"""JSON endpoints for programs, signed in with the same accounts as the web page.

The companion browser extension uses these routes to push a URL into the queue
from any page. They are deliberately separate from the HTML form routes in
``routes.py``:

* Credentials arrive in an ``Authorization: Basic`` header instead of a session
  cookie. The web page's cookie cannot serve a program: it is ``HttpOnly``, so
  no extension script can read it, and ``SameSite=lax``, so the browser will
  not attach it to a request that starts on another site.
* There is no CSRF token. CSRF protection exists because browsers attach
  cookies automatically, so a hostile page can make your browser act as you. A
  name and password that the client has to read from its own settings and put
  in a header are never attached automatically, and a page that already knew
  them would not need the forgery. Adding a CSRF check here would guard against
  nothing and break every client.
* Requests and responses are JSON, so a caller reads one ``outcome`` field
  instead of following a redirect and parsing HTML.

The accounts, the constant-time comparison, and the ban after repeated failures
all come from ``account_auth.py``, shared with the login form. A wrong password
here counts toward the same ban as a wrong password on the login page.

No ``WWW-Authenticate`` header is ever sent. That header is what makes a browser
pop up its own grey sign-in box; opening one of these URLs in a tab should just
show the JSON refusal.

No CORS headers are sent, and none are needed: a Manifest V3 browser extension
that declares host permissions for this server is exempt from CORS on its own
requests. A normal web page on another origin still cannot call these routes.
"""

from __future__ import annotations

import base64
import binascii
import logging
from pathlib import Path
from typing import TypeVar, cast

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..config import PodcastConfig
from ..credentials import load_ui_accounts, login_is_required
from ..log_timezone import local_now
from ..media.sources import channel_feed, source_kind
from ..schedule import next_scheduled_run, scheduled_run_is_overdue
from ..state.activity_store import NO_ACTIVITY_MESSAGE, ActivityLogStore
from ..state.archive_store import ArchiveStore
from ..state.auth_store import AuthStore
from ..state.bypass_store import BypassStore
from ..state.queue_store import QueueStore
from ..state.run_state_store import RunStateStore
from ..trigger import DownloadTrigger
from ..version import APP_VERSION
from .account_auth import CredentialCheck, check_credentials
from .auth import client_ip
from .queue_actions import (
    AddUrlOutcome,
    PauseOutcome,
    add_url_to_queue,
    set_source_paused,
)

_logger = logging.getLogger("web.api_routes")
_Dependency = TypeVar("_Dependency")

router = APIRouter(prefix="/api")

# Longest URL the API accepts. Real media URLs are a few hundred characters at
# most; the limit stops a client from writing an enormous line into urls.txt.
MAX_URL_LENGTH = 2048
# The complete JSON document is only one URL and one boolean. Requiring a small
# declared body length lets middleware reject unauthenticated oversized uploads
# before FastAPI reads and validates them in memory.
MAX_API_REQUEST_BODY_BYTES = 4096
# How many activity lines /api/activity returns by default, and at most.
DEFAULT_ACTIVITY_LINES = 50
MAX_ACTIVITY_LINES = 500

# What each refusal means to the caller. The messages avoid saying whether the
# account name exists, which is the same reason the login page says only
# "Invalid username or password".
REFUSAL_STATUS: dict[CredentialCheck, tuple[int, str]] = {
    CredentialCheck.NO_ACCOUNTS_CONFIGURED: (
        503,
        "Login is locked: .env sets an account, but none is valid (for "
        "example a name without a password). Fix UI_USERNAME and UI_PASSWORD "
        "and restart.",
    ),
    CredentialCheck.BANNED: (
        429,
        "Too many failed attempts from this address. Try again later.",
    ),
    CredentialCheck.OVERSIZED: (400, "Credentials are too long."),
    CredentialCheck.WRONG: (401, "Invalid username or password."),
}

# Plain-language explanation of every outcome, returned so a client can show a
# message without hard-coding one per key.
OUTCOME_MESSAGES: dict[AddUrlOutcome, str] = {
    AddUrlOutcome.ADDED: "Added to the queue.",
    AddUrlOutcome.DUPLICATE: "Already in the queue.",
    AddUrlOutcome.PAUSED: "Already in the queue, paused. Resume it on the web page.",
    AddUrlOutcome.ALREADY_DOWNLOADED: "Already downloaded.",
    AddUrlOutcome.INVALID: "Not a supported media URL.",
}


class AddUrlRequest(BaseModel):
    """Body of a ``POST /api/add-url`` call.

    Attributes
    ----------
    url:
        Direct video, YouTube channel, or YouTube playlist URL.
    skip_age_check:
        True to process the item now instead of waiting for the configured
        minimum video age. Ignored for channel URLs.
    """

    url: str = Field(min_length=1, max_length=MAX_URL_LENGTH)
    skip_age_check: bool = False


def _read_basic_auth_header(request: Request) -> tuple[str, str]:
    """Return the name and password from an ``Authorization: Basic`` header.

    The header carries ``base64("name:password")``. Only the first colon
    separates the two, so a password may contain colons while an account name
    may not.

    Parameters
    ----------
    request:
        Current request.

    Returns
    -------
    tuple[str, str]
        ``(username, password)``.

    Raises
    ------
    HTTPException
        401 when the header is missing, is not Basic, or cannot be decoded.
    """
    scheme, _, encoded = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "basic" or not encoded.strip():
        raise HTTPException(
            status_code=401,
            detail=(
                "Send your web interface username and password in an "
                "Authorization: Basic header."
            ),
        )

    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise HTTPException(
            status_code=401, detail="Malformed Authorization header."
        ) from None

    username, separator, password = decoded.partition(":")
    if not separator:
        raise HTTPException(status_code=401, detail="Malformed Authorization header.")
    return username, password


def _require_account(request: Request) -> None:
    """Reject the request unless it carries a valid account name and password.

    Parameters
    ----------
    request:
        Current request, read for its ``Authorization`` header and client
        address.

    Raises
    ------
    HTTPException
        With the status and message from :data:`REFUSAL_STATUS` for whatever
        went wrong.
    """
    state = request.app.state
    # With login off, the API is as open as the web page; any header, or none,
    # is accepted.
    if not login_is_required(_dependency(state, "credentials_file", Path)):
        return

    username, password = _read_basic_auth_header(request)
    outcome = check_credentials(
        username,
        password,
        load_accounts=lambda: load_ui_accounts(
            _dependency(state, "credentials_file", Path)
        ),
        auth_store=_dependency(state, "auth_store", AuthStore),
        client_address=client_ip(
            request,
            _dependency(state, "config", PodcastConfig).trust_x_forwarded_for,
        ),
    )
    if outcome is CredentialCheck.ACCEPTED:
        return

    status_code, detail = REFUSAL_STATUS[outcome]
    _logger.info("API sign-in refused for %r: %s", username, outcome)
    raise HTTPException(status_code=status_code, detail=detail)


@router.get("/ping")
def ping(request: Request) -> JSONResponse:
    """Confirm the server is reachable and the caller's account is accepted.

    The extension's settings page calls this behind its "Test connection"
    button, so a wrong address or a wrong password is reported once, at setup,
    instead of silently failing later on a real submission.
    """
    _require_account(request)
    credentials_file = _dependency(request.app.state, "credentials_file", Path)
    return JSONResponse(
        {
            "ok": True,
            "app": "podcast-downloader",
            "version": APP_VERSION,
            # Lets a client say "connected, login off" instead of implying the
            # password it sent was checked.
            "login_required": login_is_required(credentials_file),
        }
    )


@router.get("/health")
def health(request: Request) -> JSONResponse:
    """Report whether the scheduled run actually happened.

    A downloader can fail by doing nothing, and doing nothing is silent: no
    download fails, so no notification is sent. Nothing inside a dead container
    can report that it is dead, so this endpoint exists to be polled from
    outside by a monitor such as Uptime Kuma.

    The status code carries the answer, so a monitor needs no JSON parsing:
    200 while runs are happening on schedule, 503 once the run that was due is
    late by more than the allowance in ``src/podcast_downloader/schedule.py``. ``/api/ping`` cannot
    replace this: it stays cheerful while the web server answers and the
    scheduler behind it is dead.

    Returns
    -------
    JSONResponse
        The last run, the next run, and whether the schedule is being kept.
    """
    _require_account(request)

    state = request.app.state
    run_state = _dependency(state, "run_state_store", RunStateStore).load()
    config = _dependency(state, "config", PodcastConfig)
    now = local_now()
    next_run = next_scheduled_run(
        now,
        run_hour=config.scheduled_run_hour,
        interval_days=config.scheduled_run_interval_days,
    )
    overdue = scheduled_run_is_overdue(
        run_state.finished_at,
        now=now,
        run_hour=config.scheduled_run_hour,
        interval_days=config.scheduled_run_interval_days,
        run_in_progress=run_state.is_running,
    )
    if run_state.is_running:
        status = "running"
    elif overdue:
        status = "overdue"
    else:
        status = "ok"

    return JSONResponse(
        {
            "ok": not overdue,
            "status": status,
            "last_run_finished_at": (
                run_state.finished_at.isoformat() if run_state.finished_at else None
            ),
            "last_run_kind": str(run_state.kind),
            "next_run_at": next_run.isoformat(),
        },
        status_code=503 if overdue else 200,
    )


@router.post("/add-url")
def add_url(request: Request, payload: AddUrlRequest) -> JSONResponse:
    """Add one URL to the download queue.

    Parameters
    ----------
    request:
        Current request, used for the sign-in check and the shared stores.
    payload:
        Parsed JSON body holding the URL and the immediate-processing flag.

    Returns
    -------
    JSONResponse
        ``{"outcome", "message", "url", "immediate"}``. Status 200 for a URL
        that was accepted, was already queued, or was already downloaded; 400
        when the URL is not a supported media link.
    """
    _require_account(request)

    state = request.app.state
    result = add_url_to_queue(
        payload.url,
        skip_age_check=payload.skip_age_check,
        queue_store=_dependency(state, "queue_store", QueueStore),
        archive_store=_dependency(state, "archive_store", ArchiveStore),
        bypass_store=_dependency(state, "bypass_store", BypassStore),
        download_trigger=_dependency(state, "download_trigger", DownloadTrigger),
    )

    # URLs can contain signed query strings or user information. Queue and
    # downloader logs already record operational details where needed; the API
    # access line should not make another plaintext copy of those secrets.
    _logger.info("API add-url outcome: %s", result.outcome)

    status_code = 400 if result.outcome is AddUrlOutcome.INVALID else 200
    return JSONResponse(
        {
            "outcome": str(result.outcome),
            "message": OUTCOME_MESSAGES[result.outcome],
            "url": result.url,
            "immediate": result.scheduler_woken,
        },
        status_code=status_code,
    )


@router.get("/queue")
def list_queue(request: Request) -> JSONResponse:
    """List the saved sources, the same list the queue page shows.

    Returns
    -------
    JSONResponse
        ``{"sources": [{"url", "name", "author", "kind", "feed", "paused"},
        ...]}``, active sources in queue order, then paused ones. ``paused`` is
        true for a source that runs skip until it is resumed. ``kind`` is
        ``channel``, ``playlist``, or ``video``; ``feed`` is
        ``videos`` or ``lives`` for a channel and ``null`` otherwise. ``name`` is
        the channel, playlist, or video name and ``author`` the channel behind
        a playlist or video; both are ``null`` until the background lookup has
        finished, and asking starts that lookup.
    """
    _require_account(request)
    state = request.app.state
    queue_store = _dependency(state, "queue_store", QueueStore)
    active_urls = queue_store.load_normalized_urls()
    paused_urls = queue_store.load_paused_urls()
    resolver = getattr(state, "source_name_resolver", None)
    names = {}
    if resolver is not None:
        resolver.request(active_urls + paused_urls)
        names = resolver.read_names()
    return JSONResponse(
        {
            "sources": [
                {
                    "url": url,
                    "name": names[url].name if url in names else None,
                    "author": names[url].author if url in names else None,
                    "kind": str(source_kind(url)),
                    "feed": _feed_value(url),
                    "paused": paused,
                }
                for urls, paused in ((active_urls, False), (paused_urls, True))
                for url in urls
            ]
        }
    )


class SourceUrlRequest(BaseModel):
    """Body of a ``POST /api/pause`` or ``POST /api/resume`` call.

    Attributes
    ----------
    url:
        Source URL as ``GET /api/queue`` lists it, or any other spelling of it.
    """

    url: str = Field(min_length=1, max_length=MAX_URL_LENGTH)


def _set_paused_response(
    request: Request, payload: SourceUrlRequest, *, pause: bool
) -> JSONResponse:
    """Pause or resume one source and describe the result as JSON."""
    _require_account(request)
    state = request.app.state
    outcome = set_source_paused(
        payload.url,
        pause=pause,
        queue_store=_dependency(state, "queue_store", QueueStore),
        activity_store=_dependency(state, "activity_store", ActivityLogStore),
    )
    if outcome is PauseOutcome.SINGLE_VIDEO:
        return JSONResponse(
            {
                "changed": False,
                "message": "Only channels and playlists can be paused. "
                "Delete a single video instead.",
            },
            status_code=400,
        )
    if outcome is PauseOutcome.NOT_FOUND:
        expected = "active" if pause else "paused"
        return JSONResponse(
            {"changed": False, "message": f"No {expected} source has that URL."},
            status_code=404,
        )
    return JSONResponse(
        {
            "changed": True,
            "message": "Paused. Runs skip it until it is resumed."
            if pause
            else "Resumed. The next run checks it again.",
        }
    )


@router.post("/pause")
def pause_source(request: Request, payload: SourceUrlRequest) -> JSONResponse:
    """Stop downloading one source without deleting it, like **Pause**.

    Returns
    -------
    JSONResponse
        200 ``{"changed": true, "message"}``; 400 for a single video, which
        cannot be paused; or 404 when no active source has that URL.
    """
    return _set_paused_response(request, payload, pause=True)


@router.post("/resume")
def resume_source(request: Request, payload: SourceUrlRequest) -> JSONResponse:
    """Put one paused source back into the runs, like **Resume**.

    Returns
    -------
    JSONResponse
        200 ``{"changed": true, "message"}``, or 404 when no paused source has
        that URL.
    """
    return _set_paused_response(request, payload, pause=False)


def _feed_value(url: str) -> str | None:
    """Return ``"videos"`` or ``"lives"`` for a channel, ``None`` otherwise."""
    feed = channel_feed(url)
    return str(feed) if feed is not None else None


@router.get("/activity")
def recent_activity(
    request: Request, lines: int = DEFAULT_ACTIVITY_LINES
) -> JSONResponse:
    """Return the newest lines of the activity log, oldest first.

    Each line reads ``[YYYY-MM-DD HH:MM] Event: detail``, for example
    ``[2026-10-11 06:03] Downloaded: Show - Episode [id].mp3``. This is how a
    client answers "what downloaded today?" or "did the last run fail?".

    Parameters
    ----------
    request:
        Current request.
    lines:
        How many lines to return, from 1 to ``MAX_ACTIVITY_LINES``.

    Returns
    -------
    JSONResponse
        ``{"lines": [str, ...]}``; empty before the first run.
    """
    _require_account(request)
    if not 1 <= lines <= MAX_ACTIVITY_LINES:
        raise HTTPException(
            status_code=400,
            detail=f"lines must be between 1 and {MAX_ACTIVITY_LINES}.",
        )
    tail = _dependency(request.app.state, "activity_store", ActivityLogStore).read_tail(
        lines
    )
    if tail == NO_ACTIVITY_MESSAGE:
        return JSONResponse({"lines": []})
    return JSONResponse({"lines": [line for line in tail.splitlines() if line]})


@router.post("/run")
def run_queue_now(request: Request) -> JSONResponse:
    """Start a whole-queue run now, like **Run queue now** on the web page.

    The schedule does not move. A run already in progress is not doubled,
    because two runs over one queue would fight over the same state files.

    Returns
    -------
    JSONResponse
        202 ``{"started": true}``, or 409 ``{"started": false}`` while a run is
        already going.
    """
    _require_account(request)
    state = request.app.state
    if _dependency(state, "run_state_store", RunStateStore).load().is_running:
        return JSONResponse(
            {"started": False, "message": "A run is already in progress."},
            status_code=409,
        )
    _dependency(state, "download_trigger", DownloadTrigger).queue_full_queue_run()
    return JSONResponse(
        {"started": True, "message": "Run started. Check /api/activity for progress."},
        status_code=202,
    )


def _dependency(
    state: object, name: str, expected_type: type[_Dependency]
) -> _Dependency:
    """Return one collaborator that ``create_app`` attached to application state.

    Parameters
    ----------
    state:
        The FastAPI ``app.state`` object.
    name:
        Attribute name of the collaborator.
    expected_type:
        The type expected, used for the failure message.

    Returns
    -------
    _Dependency
        The stored collaborator.

    Raises
    ------
    RuntimeError
        When the attribute is missing. Unlike the HTML routes, these endpoints
        have no fallback: an application built without ``create_app`` is a
        programming error, not a bad request.
    """
    value = getattr(state, name, None)
    if value is None:
        raise RuntimeError(
            f"app.state.{name} is not set; expected a {expected_type.__name__}"
        )
    return cast(_Dependency, value)
