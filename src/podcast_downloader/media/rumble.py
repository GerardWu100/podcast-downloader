"""Recognize and list Rumble channels.

A Rumble channel has one page per tab: ``/c/<name>/videos`` for uploads and
``/c/<name>/livestreams`` for streams (``/user/<name>/...`` works the same
way). yt-dlp's Rumble channel extractor drops the tab and lists the channel's
front page, which mixes both, so this module reads the tab pages itself.

Each tab page carries its list as JSON inside the page::

    <rum-videos-grid>
        <script type="application/json">{"items": [{"object_type": "video",
            "url": "https://rumble.com/v7jr5a0-....html",
            "upload_date": "2026-12-11T17:16:08+00:00", "is_short": false,
            "live": false, "livestream_status": null, ...}, ...]}</script>

About 24 items per page, newest first; ``?page=2`` gives the next ones.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from .urls import is_rumble_url
from .youtube import (
    CHANNEL_CANDIDATES_PER_PLACE,
    ExpandedEntry,
    filter_channel_entries,
)

RUMBLE_SITE_URL = "https://rumble.com"
RUMBLE_CHANNEL_ROUTES = {"c", "user"}
RUMBLE_VIDEOS_TAB = "videos"
RUMBLE_LIVES_TAB = "livestreams"
# The JSON list inside a channel tab page; see the module docstring.
RUMBLE_VIDEO_LIST_PATTERN = re.compile(
    r"<rum-videos-grid>\s*<script type=\"application/json\">(?P<json>.*?)</script>",
    re.DOTALL,
)
# Pages read at most per listing. Page 1 already holds about 24 items, more
# than the default 2 places x 6 candidates.
RUMBLE_MAX_LISTING_PAGES = 5
# Rumble's own browser user agent target; the curl-cffi transport must match
# the target yt-dlp uses for the same site.
RUMBLE_PAGE_IMPERSONATE_TARGET = "chrome"
RUMBLE_PAGE_FETCH_TIMEOUT_SECONDS = 60
# ``livestream_status`` codes seen on tab pages: 2 = live now, 0 = ended,
# null = never a stream. Any other code is treated as not started yet.
RUMBLE_LIVESTREAM_STATUS_LIVE = 2
RUMBLE_LIVESTREAM_STATUS_ENDED = 0

FetchPage = Callable[[str], str]


def fetch_page_impersonating_chrome(url: str) -> str:
    """Return a page's HTML using Chrome's network fingerprint when possible.

    Rumble's Cloudflare refuses ordinary HTTP clients. ``curl_cffi`` arrives
    with the ``yt-dlp[curl-cffi]`` install, so it is imported only here, when a
    Rumble page is actually read. Without it the request goes out through
    urllib, which Cloudflare may refuse.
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


def _channel_path_parts(url: str) -> list[str] | None:
    """Return ``[route, name, *rest]`` for a Rumble channel URL, else ``None``."""
    if not is_rumble_url(url):
        return None
    path_parts = [part for part in urlparse(url).path.split("/") if part]
    if len(path_parts) >= 2 and path_parts[0] in RUMBLE_CHANNEL_ROUTES:
        return path_parts
    return None


def is_rumble_channel_url(url: str) -> bool:
    """Return whether ``url`` is a Rumble channel, such as ``rumble.com/c/name``."""
    return _channel_path_parts(url) is not None


def is_rumble_lives_url(url: str) -> bool:
    """Return whether a Rumble channel URL selects the livestreams tab."""
    path_parts = _channel_path_parts(url)
    return bool(path_parts and path_parts[2:3] == [RUMBLE_LIVES_TAB])


def rumble_channel_tab_url(url: str, page: int = 1) -> str:
    """Return the tab page to list for one Rumble channel URL.

    ``/c/name`` and ``/c/name/videos`` list uploads; ``/c/name/livestreams``
    lists streams. Any other tab, such as ``/shorts``, falls back to uploads.
    """
    path_parts = _channel_path_parts(url)
    if path_parts is None:
        raise ValueError(f"not a Rumble channel URL: {url}")
    tab = RUMBLE_LIVES_TAB if is_rumble_lives_url(url) else RUMBLE_VIDEOS_TAB
    page_query = f"?page={page}" if page > 1 else ""
    return f"{RUMBLE_SITE_URL}/{path_parts[0]}/{path_parts[1]}/{tab}{page_query}"


def parse_rumble_channel_items(page_html: str) -> list[dict[str, Any]]:
    """Return the video items listed on one channel tab page.

    Raises
    ------
    ValueError
        When the page has no readable video list, for example because Rumble
        changed its layout or served a block page.
    """
    match = RUMBLE_VIDEO_LIST_PATTERN.search(page_html)
    if match is None:
        raise ValueError("no video list on the Rumble channel page")
    listing = json.loads(match.group("json"))
    items = listing.get("items") if isinstance(listing, dict) else None
    if not isinstance(items, list):
        raise ValueError("unreadable video list on the Rumble channel page")
    return [
        item
        for item in items
        if isinstance(item, dict)
        and item.get("object_type") == "video"
        and isinstance(item.get("url"), str)
    ]


def rumble_live_status(item: dict[str, Any]) -> str:
    """Translate one listed item into yt-dlp's ``live_status`` words.

    Example: ``{"live": true, "livestream_status": 2}`` -> ``"is_live"``.
    """
    if item.get("is_processing"):
        return "post_live"
    status = item.get("livestream_status")
    if item.get("live") or status == RUMBLE_LIVESTREAM_STATUS_LIVE:
        return "is_live"
    if item.get("live_placeholder") or (
        status is not None and status != RUMBLE_LIVESTREAM_STATUS_ENDED
    ):
        return "is_upcoming"
    if item.get("live_streamed_on"):
        return "was_live"
    return "not_live"


def _expanded_entry(item: dict[str, Any]) -> ExpandedEntry:
    """Turn one listed item into the fields the channel filter reads."""
    video_url = item["url"].split("?", 1)[0]
    timestamp_raw = "NA"
    upload_date = item.get("upload_date")
    if isinstance(upload_date, str):
        try:
            timestamp_raw = str(int(datetime.fromisoformat(upload_date).timestamp()))
        except ValueError:
            pass
    return ExpandedEntry(
        video_url=video_url,
        timestamp_raw=timestamp_raw,
        upload_date="NA",
        live_status=rumble_live_status(item),
        is_short=bool(item.get("is_short")),
    )


def _list_items(
    url: str, wanted_count: int, fetch_page: FetchPage
) -> list[dict[str, Any]]:
    """Read tab pages until ``wanted_count`` items or the last page.

    Only a failure on page 1 propagates. A channel with few videos has no page
    2, and Rumble may answer it with an error, so a later failure ends the
    listing with the items already read.
    """
    items: list[dict[str, Any]] = []
    for page in range(1, RUMBLE_MAX_LISTING_PAGES + 1):
        try:
            page_items = parse_rumble_channel_items(
                fetch_page(rumble_channel_tab_url(url, page))
            )
        except Exception:
            if page == 1:
                raise
            break
        items.extend(page_items)
        if not page_items or len(items) >= wanted_count:
            break
    return items


def expand_rumble_channel(
    url: str,
    channel_count: int,
    logger: logging.Logger,
    fetch_page: FetchPage = fetch_page_impersonating_chrome,
) -> list[str]:
    """Return the newest ``channel_count`` finished videos of one Rumble tab.

    Shorts and streams that are live, scheduled, or still processing are
    skipped, as on YouTube. There is no minimum age: SponsorBlock covers
    YouTube only, so a Rumble episode has nothing to wait for.

    Returns
    -------
    list[str]
        Video page URLs, newest first, or an empty list when the page could
        not be read.
    """
    logger.info("Expanding: %s", rumble_channel_tab_url(url))
    try:
        items = _list_items(
            url, channel_count * CHANNEL_CANDIDATES_PER_PLACE, fetch_page
        )
    except Exception as exc:  # noqa: BLE001
        # A network error, a block page, or a changed layout all mean the
        # same thing here: nothing could be listed this run.
        logger.error("Could not list Rumble channel %s: %s", url, exc)
        return []
    logger.info("Fetched %s entries from the Rumble channel", len(items))
    return filter_channel_entries(
        [_expanded_entry(item) for item in items],
        channel_count,
        min_channel_video_age_hours=0,
        logger=logger,
    )


def get_rumble_channel_name(
    url: str,
    logger: logging.Logger,
    fetch_page: FetchPage = fetch_page_impersonating_chrome,
) -> str | None:
    """Return the channel's display name, read from its first listed video."""
    try:
        items = parse_rumble_channel_items(fetch_page(rumble_channel_tab_url(url)))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read Rumble channel name for %s: %s", url, exc)
        return None
    for item in items:
        owner = item.get("by")
        name = owner.get("name") if isinstance(owner, dict) else None
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None
