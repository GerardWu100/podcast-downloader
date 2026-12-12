"""Tests for reading Rumble media from the embed page."""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

import pytest

from podcast_downloader.downloads.rumble_fallback import (
    RumbleFallbackError,
    RumbleStreamNotFinishedError,
    find_rumble_video,
)
from podcast_downloader.downloads.ytdlp_client import (
    RUMBLE_FALLBACK_LABEL,
    YtDlpClient,
)

PAGE_URL = "https://rumble.com/v7jk1vo-america-first-ep.-1789.html"
EMBED_URL = "https://rumble.com/embed/v7hdoy6/"
AUDIO_URL = "https://cdn.example.test/video/ew7lB.Gaa.rec.aac"
HLS_URL = "https://rumble.com/hls-vod/qPbCa8Beb1Y/playlist.m3u8"
EXTRACTOR_403 = (
    "ERROR: [RumbleEmbed] v7hdoy6: Unable to download JSON metadata: "
    "HTTP Error 403: Forbidden"
)


def embed_page(record: dict) -> str:
    """Return embed-page HTML shaped like Rumble's player script."""
    return (
        '<html><script>p.b={};p.f["v7hdoy6"]='
        + json.dumps(record).replace("/", "\\/")
        + ";p.f.other=1;</script></html>"
    )


FULL_RECORD = {
    "fps": 30,
    # Shaped like Rumble's real ``ua`` map: formats nested under height keys.
    "ua": {
        "tar": {"360": {"url": "https://cdn.example.test/a.tar", "meta": {}}},
        "audio": {"192": {"url": AUDIO_URL, "meta": {"bitrate": 194}}},
        "hls": {"auto": {"url": HLS_URL}},
    },
    "i": "https://cdn.example.test/thumb.jpg",
    "title": "Episode | Part 1",
    "author": {"name": "Some Show", "url": "https://rumble.com/c/someshow"},
    "duration": 13642,
    "pubDate": "2026-12-08T02:07:41+00:00",
}


def fake_site(pages: dict[str, str]):
    """Return a fetch function that serves ``pages`` and records requests."""
    requested: list[str] = []

    def fetch(url: str) -> str:
        requested.append(url)
        if url not in pages:
            raise OSError(f"HTTP Error 403: {url}")
        return pages[url]

    return fetch, requested


def test_page_url_reads_embed_record_with_metadata() -> None:
    """A page URL leads to the embed page, whose record fills the info JSON."""
    fetch, requested = fake_site(
        {
            PAGE_URL: '<script>{"embedUrl":"https:\\/\\/rumble.com\\/embed\\/v7hdoy6\\/"}',
            EMBED_URL: embed_page(FULL_RECORD),
        }
    )

    video = find_rumble_video(PAGE_URL, fetch)

    assert requested == [PAGE_URL, EMBED_URL]
    assert video.embed_id == "v7hdoy6"
    assert [fmt["format_id"] for fmt in video.info["formats"]] == ["audio", "hls"]
    assert video.info["formats"][0]["url"] == AUDIO_URL
    assert video.info["formats"][0]["vcodec"] == "none"
    assert video.info["title"] == "Episode | Part 1"
    assert video.info["uploader"] == "Some Show"
    assert video.info["timestamp"] == 1796695661
    assert video.info["webpage_url"] == PAGE_URL


def test_embed_url_skips_page_and_survives_missing_metadata() -> None:
    """With only a media URL, the video still downloads, named by its ID."""
    fetch, requested = fake_site(
        # The flat ``u`` map also counts.
        {EMBED_URL: embed_page({"u": {"hls": {"url": HLS_URL}}})}
    )

    video = find_rumble_video("https://rumble.com/embed/v7hdoy6/", fetch)

    assert requested == [EMBED_URL]
    assert video.info["title"] == "v7hdoy6"
    assert "uploader" not in video.info
    assert video.info["formats"] == [
        {"format_id": "hls", "url": HLS_URL, "ext": "mp4", "protocol": "m3u8"}
    ]


@pytest.mark.parametrize(
    "embed_html",
    [
        "<html>no player script</html>",
        embed_page({"ua": {"tar": {"360": {"url": "https://x.test/a.tar"}}}}),
        '<script>p.f["v7hdoy6"]={"ua": broken</script>',
    ],
)
def test_embed_page_without_media_raises(embed_html: str) -> None:
    """No record, no usable format, or broken JSON is a clear fallback error."""
    fetch, _ = fake_site({EMBED_URL: embed_html})

    with pytest.raises(RumbleFallbackError):
        find_rumble_video(EMBED_URL, fetch)


def make_client(tmp_path: Path, fetch, outcomes: list[int], commands: list):
    """Build a client whose yt-dlp runs return ``outcomes`` in order.

    A zero outcome writes an MP3, like a real successful download.
    """

    def fake_run(command: list[str], **_: object):
        commands.append(command)
        returncode = outcomes[len(commands) - 1]
        if returncode == 0:
            info_file = Path(command[command.index("--load-info-json") + 1])
            assert json.loads(info_file.read_text(encoding="utf-8"))["id"]
            (tmp_path / "work" / "Some Show - Episode [v7hdoy6].mp3").write_text(
                "audio", encoding="utf-8"
            )
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(command, 1, stdout="", stderr=EXTRACTOR_403)

    return YtDlpClient(
        cookies_file=None,
        always_use_cookies=False,
        logger=logging.getLogger("test.rumble"),
        run_command=fake_run,
        fetch_page=fetch,
    )


def test_extractor_403_falls_back_to_embed_page(tmp_path: Path) -> None:
    """The JSON-metadata 403 is recovered through the embed page."""
    fetch, _ = fake_site({EMBED_URL: embed_page(FULL_RECORD)})
    commands: list[list[str]] = []
    client = make_client(tmp_path, fetch, [1, 0], commands)

    result = client.download(EMBED_URL, tmp_path / "work")

    assert result.final.returncode == 0
    assert result.final.label == RUMBLE_FALLBACK_LABEL
    assert [path.name for path in result.changed_audio_files] == [
        "Some Show - Episode [v7hdoy6].mp3"
    ]
    fallback_command = commands[1]
    assert fallback_command[fallback_command.index("--impersonate") + 1] == "chrome"
    assert "--extract-audio" in fallback_command
    assert "--" not in fallback_command
    # The info JSON is scratch state and must not outlive the attempt.
    assert not list((tmp_path / "work").glob("*.info.json"))
    assert RUMBLE_FALLBACK_LABEL in result.diagnostic_report()


def test_unusable_embed_page_keeps_extractor_error(tmp_path: Path) -> None:
    """When the fallback finds nothing, the original 403 stays the reason."""
    fetch, _ = fake_site({})
    commands: list[list[str]] = []
    client = make_client(tmp_path, fetch, [1], commands)

    result = client.download(EMBED_URL, tmp_path / "work")

    assert len(result.attempts) == 1
    assert result.activity_reason().startswith("ERROR: [RumbleEmbed]")
    assert not result.failure_blames_the_video()


def test_other_sites_never_use_the_rumble_fallback(tmp_path: Path) -> None:
    """The fallback is Rumble-only."""
    fetch, requested = fake_site({})
    commands: list[list[str]] = []
    client = make_client(tmp_path, fetch, [1], commands)

    client.download("https://videos.example.com/watch/1", tmp_path / "work")

    assert len(commands) == 1
    assert requested == []


def test_record_with_javascript_tail_keeps_json_members() -> None:
    """Rumble ends the record with JavaScript; the JSON part must still load."""
    html = embed_page(FULL_RECORD)[: -len(";p.f.other=1;</script></html>")]
    html = html[:-1] + ',"viewer_id":"x", loaded:v()};</script>'
    fetch, _ = fake_site({EMBED_URL: html})

    video = find_rumble_video(EMBED_URL, fetch)

    assert video.info["title"] == "Episode | Part 1"
    assert video.info["formats"][0]["url"] == AUDIO_URL


@pytest.mark.parametrize(
    "live_fields",
    [{"live": 2}, {"live": 1, "livestream_has_dvr": True}],
)
def test_live_or_scheduled_stream_is_not_recorded(live_fields: dict) -> None:
    """The fallback must not record a running or future livestream."""
    fetch, _ = fake_site({EMBED_URL: embed_page({**FULL_RECORD, **live_fields})})

    with pytest.raises(RumbleStreamNotFinishedError, match="live"):
        find_rumble_video(EMBED_URL, fetch)


def test_live_stream_after_extractor_403_waits_without_download(
    tmp_path: Path,
) -> None:
    """When only the embed page answers, it still tells a live stream apart."""
    fetch, _ = fake_site({EMBED_URL: embed_page({**FULL_RECORD, "live": 2})})
    commands: list[list[str]] = []
    client = make_client(tmp_path, fetch, [1], commands)

    result = client.download(EMBED_URL, tmp_path / "work")

    assert result.is_unfinished_stream() is True
    assert len(commands) == 1
    assert result.changed_audio_files == []


def test_live_filter_skip_does_not_start_the_fallback(tmp_path: Path) -> None:
    """yt-dlp already saw the stream is live; the embed page has nothing to add."""
    fetch, requested = fake_site({EMBED_URL: embed_page(FULL_RECORD)})
    commands: list[list[str]] = []

    def fake_run(command: list[str], **_: object):
        commands.append(command)
        return subprocess.CompletedProcess(
            command,
            0,
            stdout="[download] Live show does not pass filter (...), skipping ..",
            stderr="",
        )

    client = YtDlpClient(
        cookies_file=None,
        always_use_cookies=False,
        logger=logging.getLogger("test.rumble"),
        run_command=fake_run,
        fetch_page=fetch,
    )

    result = client.download(PAGE_URL, tmp_path / "work")

    assert result.is_unfinished_stream() is True
    assert len(commands) == 1
    assert requested == []
