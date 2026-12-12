"""Tests for following a channel's videos, its lives, or both, on YouTube and Rumble."""

from __future__ import annotations

import json
import logging

import pytest

from podcast_downloader.downloads.service import PodcastDownloadService
from podcast_downloader.media import rumble
from podcast_downloader.media.rumble import (
    expand_rumble_channel,
    get_rumble_channel_name,
    is_rumble_channel_url,
    rumble_channel_tab_url,
    rumble_live_status,
)
from podcast_downloader.media.sources import (
    ChannelFeed,
    SourceKind,
    channel_feed,
    is_channel_or_playlist,
    source_kind,
)
from podcast_downloader.web.source_names import source_kind_label

LOGGER = logging.getLogger("test.channel_feeds")


def rumble_item(video_id: str, **fields: object) -> dict:
    """Return one listed video shaped like Rumble's tab-page JSON."""
    item = {
        "object_type": "video",
        "url": f"https://rumble.com/{video_id}-title.html",
        "upload_date": "2026-12-11T17:16:08+00:00",
        "is_short": False,
        "live": False,
        "live_placeholder": False,
        "live_streamed_on": None,
        "livestream_status": None,
        "is_processing": False,
        "by": {"type": "channel", "name": "Some Show"},
    }
    item.update(fields)
    return item


def rumble_tab_page(items: list[dict]) -> str:
    """Return channel tab HTML with the embedded video list."""
    return (
        "<html><body><rum-videos-grid>\n    "
        '<script type="application/json">\n        '
        + json.dumps({"items": items})
        + "</script></rum-videos-grid></body></html>"
    )


@pytest.mark.parametrize(
    ("url", "feed"),
    [
        ("https://www.youtube.com/@show", ChannelFeed.VIDEOS),
        ("https://www.youtube.com/@show/videos", ChannelFeed.VIDEOS),
        ("https://www.youtube.com/@show/streams", ChannelFeed.LIVES),
        (
            "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv/streams",
            ChannelFeed.LIVES,
        ),
        ("https://rumble.com/c/SomeShow", ChannelFeed.VIDEOS),
        ("https://rumble.com/c/SomeShow/videos", ChannelFeed.VIDEOS),
        ("https://rumble.com/c/SomeShow/livestreams", ChannelFeed.LIVES),
        ("https://rumble.com/user/someone/livestreams", ChannelFeed.LIVES),
        ("https://www.youtube.com/playlist?list=PL123", None),
        ("https://rumble.com/v7jr5a0-title.html", None),
    ],
)
def test_the_url_tab_chooses_the_feed_and_videos_is_the_default(
    url: str, feed: ChannelFeed | None
) -> None:
    """Videos unless the URL names the live tab of the channel."""
    assert channel_feed(url) == feed


def test_rumble_channels_are_listed_sources_and_videos_are_not() -> None:
    """A Rumble channel waits for the scheduled run like a YouTube channel."""
    assert is_channel_or_playlist("https://rumble.com/c/SomeShow")
    assert source_kind("https://rumble.com/c/SomeShow") is SourceKind.CHANNEL
    assert not is_channel_or_playlist("https://rumble.com/v7jr5a0-title.html")
    assert not is_rumble_channel_url("https://rumble.com/c/")
    assert not is_rumble_channel_url("https://rumble.example.com/c/SomeShow")


def test_queue_tags_tell_the_two_feeds_apart() -> None:
    """Both rows of a channel followed twice must look different."""
    assert source_kind_label("https://rumble.com/c/SomeShow") == "Channel videos"
    assert source_kind_label("https://www.youtube.com/@show/streams") == "Channel lives"
    assert source_kind_label("https://rumble.com/v7jr5a0-title.html") == "Video"


def test_rumble_tab_urls_keep_route_and_add_pages() -> None:
    """Unknown tabs list videos; later pages use ``?page=``."""
    assert (
        rumble_channel_tab_url("https://rumble.com/c/SomeShow/shorts")
        == "https://rumble.com/c/SomeShow/videos"
    )
    assert (
        rumble_channel_tab_url("https://www.rumble.com/user/x/livestreams/", page=2)
        == "https://rumble.com/user/x/livestreams?page=2"
    )


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"live": True, "livestream_status": 2}, "is_live"),
        ({"live_placeholder": True}, "is_upcoming"),
        ({"livestream_status": 1}, "is_upcoming"),
        ({"is_processing": True}, "post_live"),
        (
            {"livestream_status": 0, "live_streamed_on": "2026-12-12T14:28:02+00:00"},
            "was_live",
        ),
        ({}, "not_live"),
    ],
)
def test_rumble_items_map_to_ytdlp_live_status(fields: dict, status: str) -> None:
    """The same words as yt-dlp, so one filter rule serves both sites."""
    assert rumble_live_status(rumble_item("v1", **fields)) == status


def test_rumble_lives_skip_unfinished_streams_and_shorts() -> None:
    """Only finished streams fill the channel's places, newest first."""
    pages = {
        "https://rumble.com/c/SomeShow/livestreams": rumble_tab_page(
            [
                rumble_item("vlive", live=True, livestream_status=2),
                rumble_item("vshort", is_short=True),
                rumble_item("vdone1", livestream_status=0),
                rumble_item("vdone2", livestream_status=0),
                rumble_item("vdone3", livestream_status=0),
            ]
        )
    }

    video_urls = expand_rumble_channel(
        "https://rumble.com/c/SomeShow/livestreams", 2, LOGGER, pages.__getitem__
    )

    assert video_urls == [
        "https://rumble.com/vdone1-title.html",
        "https://rumble.com/vdone2-title.html",
    ]


def test_rumble_listing_reads_more_pages_until_enough_candidates(
    monkeypatch,
) -> None:
    """A short first page leads to page 2; an empty page ends the listing."""
    monkeypatch.setattr(rumble, "CHANNEL_CANDIDATES_PER_PLACE", 2)
    requested: list[str] = []
    pages = {
        "https://rumble.com/c/SomeShow/videos": rumble_tab_page(
            [rumble_item("v1", live=True)]
        ),
        "https://rumble.com/c/SomeShow/videos?page=2": rumble_tab_page(
            [rumble_item("v2"), rumble_item("v3")]
        ),
    }

    def fetch(url: str) -> str:
        requested.append(url)
        return pages[url]

    video_urls = expand_rumble_channel(
        "https://rumble.com/c/SomeShow", 1, LOGGER, fetch
    )

    assert video_urls == ["https://rumble.com/v2-title.html"]
    assert requested == list(pages)


def test_unreadable_rumble_page_lists_nothing() -> None:
    """A block page or changed layout reads as "no videos listed", not a crash."""

    def fetch(url: str) -> str:
        return "<html>Attention Required! | Cloudflare</html>"

    assert (
        expand_rumble_channel("https://rumble.com/c/SomeShow", 2, LOGGER, fetch) == []
    )


def test_rumble_channel_name_comes_from_the_listed_videos() -> None:
    """The queue page shows the channel's display name."""
    page = rumble_tab_page([rumble_item("v1")])

    assert (
        get_rumble_channel_name("https://rumble.com/c/SomeShow", LOGGER, lambda _: page)
        == "Some Show"
    )


def test_both_feeds_of_a_channel_publish_into_one_folder(tmp_path, monkeypatch) -> None:
    """Following videos and lives gives one podcast, not two."""
    from podcast_downloader.downloads import service as service_module

    monkeypatch.setattr(
        service_module,
        "expand_rumble_channel",
        lambda url, count, logger: [
            f"https://rumble.com/v-{url.rsplit('/', 1)[-1]}.html"
        ],
    )
    downloader = PodcastDownloadService(
        urls_file=tmp_path / "urls.txt",
        downloads_dir=tmp_path / "downloads",
        log_file=tmp_path / "download.log",
    )

    videos = downloader._expand_queue_url("https://rumble.com/c/SomeShow")
    lives = downloader._expand_queue_url("https://rumble.com/c/SomeShow/livestreams")
    youtube_videos = downloader._download_output_dir_for_source(
        "https://www.youtube.com/@show"
    )
    youtube_lives = downloader._download_output_dir_for_source(
        "https://www.youtube.com/@show/streams"
    )

    assert (
        videos[0].output_dir
        == lives[0].output_dir
        == tmp_path / "downloads" / "SomeShow"
    )
    assert videos[0].use_archive and lives[0].use_archive
    assert youtube_videos == youtube_lives == tmp_path / "downloads" / "show"
