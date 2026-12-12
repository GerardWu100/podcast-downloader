"""Classify queue sources on every supported site, and look up their names.

A queue line is one of:

| Kind     | YouTube                         | Rumble                    |
|----------|---------------------------------|---------------------------|
| channel  | ``/@name``, ``/channel/UC...``  | ``/c/name``, ``/user/name`` |
| playlist | ``/playlist?list=PL...``        | (not supported)           |
| video    | anything else                   | anything else             |

A channel follows one feed, chosen by the tab in its URL. Videos is the
default; lives is ``/streams`` on YouTube and ``/livestreams`` on Rumble. To
follow both, queue both URLs: they share one folder, so Audiobookshelf shows
one podcast.
"""

from __future__ import annotations

import logging
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple

from .rumble import get_rumble_channel_name, is_rumble_channel_url, is_rumble_lives_url
from .youtube import (
    fetch_ytdlp_print_line,
    first_readable_value,
    is_youtube_channel_or_playlist,
    is_youtube_lives_url,
    is_youtube_playlist,
)


class SourceKind(StrEnum):
    """What a queue source is, which decides how it is named and handled."""

    CHANNEL = "channel"
    PLAYLIST = "playlist"
    VIDEO = "video"


class ChannelFeed(StrEnum):
    """Which of a channel's lists a queue source follows."""

    VIDEOS = "videos"
    LIVES = "lives"


class SourceName(NamedTuple):
    """How a queue source is shown: its name, and who made it.

    Attributes
    ----------
    name:
        Channel name, playlist title, or video title.
    author:
        The channel behind a playlist or video, or ``None`` for a channel,
        which is its own author.
    """

    name: str
    author: str | None


def is_channel_or_playlist(url: str) -> bool:
    """Return whether a queue URL must be listed before anything downloads."""
    return is_youtube_channel_or_playlist(url) or is_rumble_channel_url(url)


def source_kind(url: str) -> SourceKind:
    """Return whether a queue URL is a channel, a playlist, or one video."""
    if is_youtube_playlist(url):
        return SourceKind.PLAYLIST
    if is_channel_or_playlist(url):
        return SourceKind.CHANNEL
    return SourceKind.VIDEO


def channel_feed(url: str) -> ChannelFeed | None:
    """Return the feed a channel URL follows, or ``None`` for other sources."""
    if source_kind(url) is not SourceKind.CHANNEL:
        return None
    if is_youtube_lives_url(url) or is_rumble_lives_url(url):
        return ChannelFeed.LIVES
    return ChannelFeed.VIDEOS


def get_source_display_name(
    url: str,
    logger: logging.Logger,
    cookies_file: Path | None = None,
    always_use_cookies: bool = False,
) -> SourceName | None:
    """Return the name a person knows a queue source by, and its author.

    A Rumble channel's name comes from its tab page. Everything else takes one
    flat ``yt-dlp`` call that reads the playlist-level fields, which are the
    channel's name for a channel URL (even on its ``/videos`` tab) and the
    playlist's title and owner for a playlist; for a single video the item's
    own title and channel are used. Examples: ``SourceName("YouTube", None)``,
    ``SourceName("Deep clean dreams", "YouTube")``.

    Returns
    -------
    SourceName | None
        ``None`` when the site could not tell, such as while YouTube is
        blocking requests. The caller keeps showing the URL then.
    """
    if is_rumble_channel_url(url):
        rumble_name = get_rumble_channel_name(url, logger)
        return SourceName(rumble_name, None) if rumble_name else None

    metadata_line = fetch_ytdlp_print_line(
        url,
        "%(playlist_channel)s\t%(playlist_uploader)s\t%(playlist_title)s"
        "\t%(title)s\t%(channel)s",
        logger,
        cookies_file,
        always_use_cookies,
    )
    if metadata_line is None:
        return None
    # Before: "YouTube\tYouTube\tYouTube - Videos\tNA\tNA" (channel URL).
    # After:  for each part, the fields worth trying, best first.
    playlist_channel, playlist_uploader, playlist_title, item_title, item_channel = (
        metadata_line.split("\t") + [""] * 5
    )[:5]
    name_fields, author_fields = {
        SourceKind.CHANNEL: ((playlist_channel, playlist_uploader, item_channel), ()),
        SourceKind.PLAYLIST: ((playlist_title,), (playlist_channel, playlist_uploader)),
        SourceKind.VIDEO: ((item_title,), (item_channel,)),
    }[source_kind(url)]
    name = first_readable_value(name_fields)
    if name is None:
        return None
    return SourceName(name, first_readable_value(author_fields))
