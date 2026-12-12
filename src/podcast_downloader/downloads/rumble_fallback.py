"""Download Rumble audio from the embed page when yt-dlp's extractor fails.

yt-dlp's Rumble extractor reads the page, finds the embed ID, then asks
``https://rumble.com/embedJS/u3/`` for a JSON video record. Rumble's Cloudflare
sometimes answers that one request with ``HTTP Error 403: Forbidden`` while the
HTML pages still load. The embed page ``https://rumble.com/embed/<id>/`` carries
the same record inline as ``p.f["<id>"]={...}``, so this module reads it from
there and hands yt-dlp a ready info JSON (``--load-info-json``).

Only the media URL is required. Title, author, date, duration, and thumbnail are
copied when present; when they are missing the episode still downloads, named
after its embed ID.
"""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..media.urls import is_rumble_url

RUMBLE_EMBED_URL_TEMPLATE = "https://rumble.com/embed/{embed_id}/"
# The page URL names the embed in its JSON-LD ``embedUrl`` and in player links.
RUMBLE_EMBED_ID_PATTERN = re.compile(r"rumble\.com\\?/embed\\?/(?P<id>[0-9a-z]+)")
# The embed page's player script stores each video as ``p.f["<id>"]={...}``.
RUMBLE_VIDEO_RECORD_PATTERN = r'\.f\["{embed_id}"\]\s*=\s*(?=\{{)'
# Rumble's own browser user agent target; the curl-cffi transport must match
# the target yt-dlp uses for the same site.
RUMBLE_PAGE_IMPERSONATE_TARGET = "chrome"
RUMBLE_PAGE_FETCH_TIMEOUT_SECONDS = 60

# Rumble's ``live`` codes, as yt-dlp's Rumble extractor reads them: 2 is live
# now; 1 is a stream not started yet when ``livestream_has_dvr`` is set.
RUMBLE_LIVE_NOW = 2
RUMBLE_LIVE_SCHEDULED = 1

FetchPage = Callable[[str], str]


class RumbleFallbackError(Exception):
    """The embed page did not give a usable media URL."""


class RumbleStreamNotFinishedError(RumbleFallbackError):
    """The embed page says the stream is live now or has not started."""


@dataclass(frozen=True)
class RumbleVideo:
    """What the fallback found for one Rumble video.

    Attributes
    ----------
    embed_id:
        Rumble embed ID, for example ``v7hdoy6``. Also the yt-dlp ``id``.
    info:
        yt-dlp info dict ready for ``--load-info-json``.
    """

    embed_id: str
    info: dict[str, Any]


def fetch_page_impersonating_chrome(url: str) -> str:
    """Return a page's HTML using Chrome's network fingerprint when possible.

    ``curl_cffi`` arrives with the ``yt-dlp[curl-cffi]`` install, so it is
    imported only here, when a fallback actually runs. Without it the request
    goes out through urllib, which Cloudflare may refuse.
    """
    try:
        from curl_cffi import requests as curl_requests
    except ImportError:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(
            request, timeout=RUMBLE_PAGE_FETCH_TIMEOUT_SECONDS
        ) as response:
            return response.read().decode("utf-8", errors="replace")

    response = curl_requests.get(
        url,
        impersonate=RUMBLE_PAGE_IMPERSONATE_TARGET,
        timeout=RUMBLE_PAGE_FETCH_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.text


def embed_id_from_url(url: str) -> str | None:
    """Return the embed ID when ``url`` is itself a Rumble embed URL."""
    match = RUMBLE_EMBED_ID_PATTERN.search(url)
    if match and is_rumble_url(url):
        return match.group("id")
    return None


def find_embed_id(page_html: str) -> str:
    """Return the first embed ID named on a Rumble video page."""
    match = RUMBLE_EMBED_ID_PATTERN.search(page_html)
    if match is None:
        raise RumbleFallbackError("no embed ID on the Rumble page")
    return match.group("id")


def _skip(text: str, position: int, characters: str) -> int:
    """Return the first position at or after ``position`` not in ``characters``."""
    while position < len(text) and text[position] in characters:
        position += 1
    return position


def _decode_json_members(text: str, object_start: int) -> dict[str, Any]:
    """Decode an object's members in order until one is not plain JSON.

    Rumble's record is a JavaScript object literal: JSON members first, then a
    tail such as ``loaded:v()`` with an unquoted key and a function call. A
    whole-object JSON decode fails on that tail, so each ``"key": value`` pair
    is decoded alone and reading stops at the first one that is not JSON.
    ``raw_decode`` does not skip whitespace, so ``_skip`` does.
    """
    decoder = json.JSONDecoder()
    members: dict[str, Any] = {}
    position = object_start + 1  # just after "{"
    while True:
        position = _skip(text, position, " \t\r\n,")
        try:
            key, position = decoder.raw_decode(text, position)
            position = _skip(text, position, " \t\r\n")
            if not isinstance(key, str) or text[position : position + 1] != ":":
                return members
            position = _skip(text, position + 1, " \t\r\n")
            value, position = decoder.raw_decode(text, position)
        except json.JSONDecodeError:
            return members
        members[key] = value


def find_video_record(embed_html: str, embed_id: str) -> dict[str, Any]:
    """Decode the JSON members of the ``p.f["<id>"]={...}`` record."""
    pattern = RUMBLE_VIDEO_RECORD_PATTERN.format(embed_id=re.escape(embed_id))
    match = re.search(pattern, embed_html)
    if match is None:
        raise RumbleFallbackError(f"no video record for {embed_id} on the embed page")
    record = _decode_json_members(embed_html, match.end())
    if not record:
        raise RumbleFallbackError("unreadable video record")
    return record


def _media_url(record: dict[str, Any], format_name: str) -> str | None:
    """Return the URL stored for one format, or ``None``.

    ``ua`` nests each format under a height key, for example
    ``"audio": {"192": {"url": ...}}`` and ``"hls": {"auto": {"url": ...}}``;
    ``u`` holds one flat ``{"url": ...}`` per format. Both are read.
    """
    for format_map in (record.get("ua"), record.get("u")):
        entry = format_map.get(format_name) if isinstance(format_map, dict) else None
        if not isinstance(entry, dict):
            continue
        candidates = [entry, *entry.values()]
        for candidate in candidates:
            url = candidate.get("url") if isinstance(candidate, dict) else None
            if isinstance(url, str) and url.startswith("https://"):
                return url
    return None


def _timestamp(raw_date: object) -> int | None:
    """Convert Rumble's ISO 8601 ``pubDate`` to Unix seconds."""
    if not isinstance(raw_date, str):
        return None
    try:
        return int(datetime.fromisoformat(raw_date).timestamp())
    except ValueError:
        return None


def build_info(record: dict[str, Any], embed_id: str, page_url: str) -> dict:
    """Turn the embed page record into a yt-dlp info dict.

    Raises
    ------
    RumbleStreamNotFinishedError
        When the stream is live or not started. The caller leaves it for a
        later run.
    RumbleFallbackError
        When neither the audio file nor the HLS playlist is present.
    """
    # A live or scheduled stream would be recorded in real time, or not at
    # all; a later run downloads the finished recording.
    live_code = record.get("live")
    if live_code == RUMBLE_LIVE_NOW or (
        live_code == RUMBLE_LIVE_SCHEDULED and record.get("livestream_has_dvr")
    ):
        raise RumbleStreamNotFinishedError("the stream is live or has not started")

    # Of the record's ``ua`` formats, a podcast needs the audio-only AAC file;
    # the HLS master playlist also carries the audio track and is the backup.
    # yt-dlp's ``--extract-audio`` picks the audio-only format first.
    formats = []
    audio_url = _media_url(record, "audio")
    if audio_url:
        formats.append(
            {
                "format_id": "audio",
                "url": audio_url,
                "ext": "aac",
                "vcodec": "none",
            }
        )
    hls_url = _media_url(record, "hls")
    if hls_url:
        # The ffmpeg-backed ``m3u8`` protocol accepts a master playlist; the
        # native HLS downloader expects a media playlist.
        formats.append(
            {"format_id": "hls", "url": hls_url, "ext": "mp4", "protocol": "m3u8"}
        )
    if not formats:
        raise RumbleFallbackError("no audio or HLS URL in the video record")

    author = record.get("author") if isinstance(record.get("author"), dict) else {}
    title = record.get("title") if isinstance(record.get("title"), str) else None
    info: dict[str, Any] = {
        "id": embed_id,
        "title": title or embed_id,
        "formats": formats,
        "webpage_url": page_url,
        "original_url": page_url,
        "extractor": "rumble:embed-page",
        "extractor_key": "RumbleEmbedPage",
        "uploader": author.get("name"),
        "channel": author.get("name"),
        "channel_url": author.get("url"),
        "timestamp": _timestamp(record.get("pubDate")),
        "duration": record.get("duration")
        if isinstance(record.get("duration"), int)
        else None,
    }
    thumbnail = record.get("i")
    if isinstance(thumbnail, str) and thumbnail.startswith("https://"):
        info["thumbnail"] = thumbnail
    return {key: value for key, value in info.items() if value is not None}


def find_rumble_video(page_url: str, fetch_page: FetchPage) -> RumbleVideo:
    """Read the embed page behind ``page_url`` and return a yt-dlp info dict.

    Parameters
    ----------
    page_url:
        Rumble page or embed URL the user queued.
    fetch_page:
        Returns a URL's HTML. Tests pass a fake; the default uses curl-cffi.

    Raises
    ------
    RumbleFallbackError
        When no embed ID, video record, or media URL can be found.
    """
    embed_id = embed_id_from_url(page_url) or find_embed_id(fetch_page(page_url))
    embed_html = fetch_page(RUMBLE_EMBED_URL_TEMPLATE.format(embed_id=embed_id))
    record = find_video_record(embed_html, embed_id)
    return RumbleVideo(embed_id=embed_id, info=build_info(record, embed_id, page_url))
