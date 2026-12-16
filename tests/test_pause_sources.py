"""Paused sources: kept in the queue file, skipped by runs, resumed in place."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from podcast_downloader.downloads.service import PodcastDownloadService
from podcast_downloader.state.activity_store import ActivityLogStore
from podcast_downloader.state.archive_store import ArchiveStore
from podcast_downloader.state.bypass_store import BypassStore
from podcast_downloader.state.queue_store import QueueStore
from podcast_downloader.web import api_routes, routes
from podcast_downloader.web.api_routes import SourceUrlRequest
from podcast_downloader.web.app import create_app
from podcast_downloader.web.queue_actions import AddUrlOutcome, add_url_to_queue

CHANNEL_URL = "https://www.youtube.com/@examplechannel"
OTHER_CHANNEL_URL = "https://www.youtube.com/@otherchannel"
VIDEO_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
SHORT_VIDEO_URL = "https://youtu.be/dQw4w9WgXcQ"
COMMENT_LINE = "# my favourite shows"


def _queue(tmp_path: Path, *lines: str) -> QueueStore:
    """Write a queue file with these lines and return its store."""
    urls_file = tmp_path / "urls.txt"
    urls_file.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return QueueStore(urls_file, logging.getLogger("test.pause"))


def test_pausing_keeps_the_line_in_place_and_runs_skip_it(tmp_path: Path) -> None:
    store = _queue(tmp_path, COMMENT_LINE, CHANNEL_URL, VIDEO_URL)

    assert store.pause_url(CHANNEL_URL) is True

    assert store.urls_file.read_text(encoding="utf-8").splitlines() == [
        COMMENT_LINE,
        f"# paused: {CHANNEL_URL}",
        VIDEO_URL,
    ]
    assert store.read_urls() == [VIDEO_URL]
    assert store.load_normalized_urls() == [VIDEO_URL]
    assert store.load_paused_urls() == [CHANNEL_URL]


def test_resuming_restores_the_original_position(tmp_path: Path) -> None:
    store = _queue(tmp_path, CHANNEL_URL, f"# paused: {OTHER_CHANNEL_URL}", VIDEO_URL)

    assert store.resume_url(OTHER_CHANNEL_URL) is True

    assert store.read_urls() == [CHANNEL_URL, OTHER_CHANNEL_URL, VIDEO_URL]
    assert store.load_paused_urls() == []


def test_pause_and_resume_match_any_spelling_of_the_url(tmp_path: Path) -> None:
    store = _queue(tmp_path, VIDEO_URL)

    assert store.pause_url(SHORT_VIDEO_URL) is True
    assert store.load_paused_urls() == [VIDEO_URL]
    assert store.resume_url(SHORT_VIDEO_URL) is True
    assert store.read_urls() == [VIDEO_URL]


def test_pause_and_resume_refuse_a_source_in_the_other_state(tmp_path: Path) -> None:
    store = _queue(tmp_path, CHANNEL_URL, f"# paused: {OTHER_CHANNEL_URL}")
    before = store.urls_file.read_text(encoding="utf-8")

    assert store.pause_url(OTHER_CHANNEL_URL) is False
    assert store.resume_url(CHANNEL_URL) is False
    assert store.pause_url(VIDEO_URL) is False
    assert store.urls_file.read_text(encoding="utf-8") == before


def test_delete_removes_a_paused_source(tmp_path: Path) -> None:
    store = _queue(tmp_path, COMMENT_LINE, f"# paused: {CHANNEL_URL}", VIDEO_URL)

    assert store.remove_url(CHANNEL_URL) is True

    assert store.urls_file.read_text(encoding="utf-8").splitlines() == [
        COMMENT_LINE,
        VIDEO_URL,
    ]


def test_appending_a_paused_source_does_not_add_an_active_copy(tmp_path: Path) -> None:
    store = _queue(tmp_path, f"# paused: {CHANNEL_URL}")

    assert store.append_urls([CHANNEL_URL, VIDEO_URL]) == 1

    assert store.read_urls() == [VIDEO_URL]
    assert store.load_paused_urls() == [CHANNEL_URL]


def test_adding_a_paused_source_reports_it_and_leaves_it_paused(
    tmp_path: Path,
) -> None:
    """A click in the extension must not quietly undo a deliberate pause."""
    store = _queue(tmp_path, f"# paused: {VIDEO_URL}")
    trigger = SimpleNamespace(
        queue_single_url_download=lambda url: (_ for _ in ()).throw(AssertionError)
    )
    logger = logging.getLogger("test.pause")

    result = add_url_to_queue(
        SHORT_VIDEO_URL,
        skip_age_check=False,
        queue_store=store,
        archive_store=ArchiveStore(tmp_path / "downloaded_urls.txt", logger),
        bypass_store=BypassStore(tmp_path / "bypass.txt", logger),
        download_trigger=trigger,
    )

    assert result.outcome is AddUrlOutcome.PAUSED
    assert store.read_urls() == []
    assert store.load_paused_urls() == [VIDEO_URL]


def _signed_in_app(tmp_path: Path, store: QueueStore):
    """Return an app and a request carrying a valid session and CSRF token."""
    app = create_app(
        replace(routes.CONFIG, urls_file=store.urls_file),
        activity_store=ActivityLogStore(tmp_path / "activity.log"),
    )
    app.state.sessions["pause-session"] = {
        "created_at": time.time(),
        "csrf_token": "pause-csrf",
    }
    request = SimpleNamespace(
        app=app,
        headers={},
        client=SimpleNamespace(host="127.0.0.1"),
        cookies={routes.SESSION_COOKIE: "pause-session"},
    )
    return app, request


def test_pause_and_resume_buttons_change_the_queue_and_log_it(tmp_path: Path) -> None:
    store = _queue(tmp_path, CHANNEL_URL, VIDEO_URL)
    app, request = _signed_in_app(tmp_path, store)

    paused = routes.pause_url_form(request, url=CHANNEL_URL, csrf_token="pause-csrf")
    assert paused.headers["location"] == "/?msg=paused"
    assert store.load_paused_urls() == [CHANNEL_URL]

    page = routes.queue_page(request, msg="paused").body.decode("utf-8")
    active_part, paused_part = page.split('class="card-label" style="margin:0">Paused')
    # The only active row left is a single video, which gets no Pause button.
    assert 'action="/pause-url"' not in active_part
    assert 'action="/run-source"' in active_part
    assert 'action="/resume-url"' in paused_part
    assert CHANNEL_URL in paused_part
    assert CHANNEL_URL not in active_part.split("Sources", 1)[1]

    resumed = routes.resume_url_form(request, url=CHANNEL_URL, csrf_token="pause-csrf")
    assert resumed.headers["location"] == "/?msg=resumed"
    assert store.read_urls() == [CHANNEL_URL, VIDEO_URL]

    activity = (tmp_path / "activity.log").read_text(encoding="utf-8")
    assert f"{CHANNEL_URL} URL has been paused" in activity
    assert f"{CHANNEL_URL} URL has been resumed" in activity

    stale = routes.resume_url_form(request, url=CHANNEL_URL, csrf_token="pause-csrf")
    assert stale.headers["location"] == "/?msg=notfound"


@pytest.mark.parametrize(
    "url",
    [
        CHANNEL_URL,
        "https://www.youtube.com/@examplechannel/streams",
        "https://www.youtube.com/playlist?list=PL1234567890abcdef",
        "https://rumble.com/c/ExampleChannel",
        "https://rumble.com/c/ExampleChannel/livestreams",
    ],
)
def test_channels_and_playlists_get_a_pause_button(tmp_path: Path, url: str) -> None:
    store = _queue(tmp_path, url)
    _, request = _signed_in_app(tmp_path, store)

    page = routes.queue_page(request).body.decode("utf-8")
    assert 'action="/pause-url"' in page


@pytest.mark.parametrize(
    "url",
    [
        VIDEO_URL,
        "https://www.youtube.com/live/dQw4w9WgXcQ",
        "https://rumble.com/v6abcde-example.html",
    ],
)
def test_a_single_video_has_no_pause_button_and_cannot_be_paused(
    tmp_path: Path, url: str
) -> None:
    """A single video leaves the queue once it downloads, so pausing has no use."""
    store = _queue(tmp_path, url)
    _, request = _signed_in_app(tmp_path, store)

    page = routes.queue_page(request).body.decode("utf-8")
    assert 'action="/pause-url"' not in page
    assert 'action="/run-source"' in page
    assert 'action="/remove-url"' in page

    refused = routes.pause_url_form(request, url=url, csrf_token="pause-csrf")
    assert refused.headers["location"] == "/?msg=pause_single_video"
    assert store.load_paused_urls() == []

    api_refused = api_routes.pause_source(
        _api_request(tmp_path, store), SourceUrlRequest(url=url)
    )
    assert api_refused.status_code == 400
    assert store.load_paused_urls() == []


def test_a_video_paused_by_hand_can_still_be_resumed(tmp_path: Path) -> None:
    store = _queue(tmp_path, f"# paused: {VIDEO_URL}")
    _, request = _signed_in_app(tmp_path, store)

    resumed = routes.resume_url_form(request, url=VIDEO_URL, csrf_token="pause-csrf")
    assert resumed.headers["location"] == "/?msg=resumed"
    assert store.read_urls() == [VIDEO_URL]


def _api_request(tmp_path: Path, store: QueueStore) -> SimpleNamespace:
    """Return an API request double with login turned off."""
    state = SimpleNamespace(
        config=replace(routes.CONFIG, trust_x_forwarded_for=False),
        credentials_file=tmp_path / "no-accounts.json",
        queue_store=store,
        activity_store=ActivityLogStore(tmp_path / "activity.log"),
    )
    return SimpleNamespace(
        headers={},
        client=SimpleNamespace(host="127.0.0.1"),
        app=SimpleNamespace(state=state),
    )


def test_api_pauses_resumes_and_lists_paused_sources(tmp_path: Path) -> None:
    store = _queue(tmp_path, CHANNEL_URL, VIDEO_URL)
    request = _api_request(tmp_path, store)

    response = api_routes.pause_source(request, SourceUrlRequest(url=CHANNEL_URL))
    assert response.status_code == 200

    sources = json.loads(api_routes.list_queue(request).body)["sources"]
    assert [(s["url"], s["paused"]) for s in sources] == [
        (VIDEO_URL, False),
        (CHANNEL_URL, True),
    ]

    again = api_routes.pause_source(request, SourceUrlRequest(url=CHANNEL_URL))
    assert again.status_code == 404

    response = api_routes.resume_source(request, SourceUrlRequest(url=CHANNEL_URL))
    assert response.status_code == 200
    assert store.read_urls() == [CHANNEL_URL, VIDEO_URL]


def test_old_episodes_of_a_paused_channel_still_expire(
    tmp_path: Path, monkeypatch
) -> None:
    """Retention covers paused channels, even when every source is paused."""
    store = _queue(tmp_path, f"# paused: {CHANNEL_URL}")
    downloader = PodcastDownloadService(
        urls_file=store.urls_file,
        downloads_dir=tmp_path / "downloads",
        log_file=tmp_path / "download.log",
        downloaded_urls_file=tmp_path / "downloaded_urls.txt",
    )
    cleaned: list[set[Path]] = []
    monkeypatch.setattr(downloader, "_run_retention_cleanup", cleaned.append)

    assert downloader.download_all() == (0, 0)

    assert cleaned == [{tmp_path / "downloads" / "examplechannel"}]
