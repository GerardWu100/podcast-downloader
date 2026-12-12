"""Recognize, normalize, and expand YouTube URLs."""

from __future__ import annotations

import logging
import re
import subprocess
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import NamedTuple
from pathlib import Path
from urllib.parse import parse_qs, urlparse, urlunparse

from .live_status import is_unfinished_live_status
from .urls import is_supported_media_url, normalized_hostname

YTDLP_MISSING_VALUE_PLACEHOLDERS = {"", "NA", "N/A", "None", "none", "null"}
YOUTUBE_CHANNEL_CONTENT_TABS = {"streams", "videos"}
YOUTUBE_CHANNEL_ID_PATTERN = re.compile(r"^UC[\w-]{20,}$")
YTDLP_METADATA_TIMEOUT_SECONDS = 30
FULL_PLAYLIST_EXPANSION_TIMEOUT_SECONDS = 300


def is_youtube_url(url: str) -> bool:
    """Return ``True`` when the URL points at a supported YouTube host."""
    hostname = normalized_hostname(url)
    return hostname in {
        "www.youtube.com",
        "youtube.com",
        "m.youtube.com",
        "youtu.be",
    }


def normalize_youtube_url(url: str) -> str:
    """Normalize a YouTube video URL to the canonical watch format.

    YouTube exposes completed livestreams through ``/live/VIDEO_ID`` as well as
    the normal ``/watch?v=VIDEO_ID`` route. Both routes refer to the same media
    item, so they must share one queue identity. Leaves channel/playlist URLs
    as-is.

    Trailing slashes are ignored on every route. A share link pasted as
    ``https://youtu.be/VIDEO_ID/`` names the same video as
    ``https://youtu.be/VIDEO_ID``, so both have to collapse to the same watch
    URL; otherwise the queue, the bypass file, and the downloaded-URL archive
    would each hold two identities for one video.
    """
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower()
    # Empty parts drop the leading slash and any trailing slash in one step.
    path_parts = [part for part in parsed.path.split("/") if part]

    if hostname == "youtu.be":
        video_id = path_parts[0] if path_parts else ""
        return f"https://www.youtube.com/watch?v={video_id}" if video_id else url

    if hostname in {
        "www.youtube.com",
        "youtube.com",
        "m.youtube.com",
    }:
        if path_parts[:1] == ["watch"] and len(path_parts) == 1:
            query = parse_qs(parsed.query)
            video_id = query.get("v", [""])[0]
            return f"https://www.youtube.com/watch?v={video_id}" if video_id else url
        if path_parts[:1] == ["live"]:
            video_id = path_parts[1] if len(path_parts) > 1 else ""
            return f"https://www.youtube.com/watch?v={video_id}" if video_id else url

    return url


def is_youtube_playlist(url: str) -> bool:
    """Return ``True`` for dedicated YouTube playlist URLs."""
    if not is_youtube_url(url):
        return False

    parsed = urlparse(url)
    return parsed.path.rstrip("/") == "/playlist" and bool(
        parse_qs(parsed.query).get("list", [""])[0]
    )


def is_channel_or_playlist(url: str) -> bool:
    """Return ``True`` for YouTube channel, user, handle, or playlist URLs."""
    if not is_youtube_url(url):
        return False

    if is_youtube_playlist(url):
        return True

    path_parts = [part for part in urlparse(url).path.split("/") if part]
    if not path_parts:
        return False
    first_part = path_parts[0]
    return first_part.startswith("@") or (
        first_part in {"c", "channel", "user"} and len(path_parts) >= 2
    )


def is_youtube_short_url(url: str) -> bool:
    """Return ``True`` for YouTube Shorts URLs."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False

    return is_youtube_url(url) and "/shorts/" in parsed.path


def looks_like_youtube_channel_id(name: str) -> bool:
    """Return whether a string looks like an opaque YouTube channel ID."""
    return bool(YOUTUBE_CHANNEL_ID_PATTERN.match(name.strip()))


def _youtube_cookie_attempts(
    url: str,
    cookies_file: Path | None,
    always_use_cookies: bool,
) -> tuple[Path | None, ...]:
    """Return the cookie order for one YouTube operation.

    Parameters
    ----------
    url:
        Media URL being queried.
    cookies_file:
        Optional Netscape-format cookie file.
    always_use_cookies:
        Whether YouTube should try cookies before a plain request.

    Returns
    -------
    tuple[Path | None, ...]
        One mode for non-YouTube or cookieless requests, otherwise the first
        mode followed by its alternate. ``None`` means no cookies.
    """
    if not is_youtube_url(url) or cookies_file is None:
        return (None,)

    # YouTube gets one retry using the other cookie choice.
    if always_use_cookies:
        return cookies_file, None
    return None, cookies_file


def _fetch_ytdlp_print_line(
    url: str,
    print_template: str,
    logger: logging.Logger,
    cookies_file: Path | None = None,
    always_use_cookies: bool = False,
) -> str | None:
    """Read the first ``yt-dlp --print`` line without downloading media.

    Parameters
    ----------
    url:
        YouTube URL whose metadata should be printed.
    print_template:
        ``yt-dlp`` field template used to format the output line.
    logger:
        Destination for failed-attempt and retry messages.
    cookies_file:
        Optional Netscape-format cookie file.
    always_use_cookies:
        Whether to try authenticated metadata before a plain request.

    Returns
    -------
    str | None
        First non-empty output line, or ``None`` when every attempt fails.
    """

    def run_once(cookies_for_attempt: Path | None) -> str | None:
        command = [
            "yt-dlp",
            "--flat-playlist",
            "--playlist-end",
            "1",
            "--print",
            print_template,
            "--sleep-requests",
            "0.5",
        ]
        if cookies_for_attempt:
            command.extend(["--cookies", str(cookies_for_attempt)])
        command.extend(["--", url])

        try:
            result = subprocess.run(
                command,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=YTDLP_METADATA_TIMEOUT_SECONDS,
                check=False,
            )
            if result.returncode == 0 and result.stdout.strip():
                metadata_line = result.stdout.strip().splitlines()[0]
                if _metadata_line_has_usable_value(metadata_line):
                    return metadata_line

            logger.warning(
                "yt-dlp metadata print failed for %s: %s",
                url,
                result.stderr.strip(),
            )
            return None
        except subprocess.TimeoutExpired:
            logger.warning("yt-dlp metadata print timed out for %s", url)
            return None
        except Exception as exc:
            logger.warning("yt-dlp metadata print error for %s: %s", url, exc)
            return None

    cookie_attempts = _youtube_cookie_attempts(
        url,
        cookies_file,
        always_use_cookies,
    )
    first_attempt_cookies = cookie_attempts[0]
    metadata_line = run_once(first_attempt_cookies)
    if metadata_line is not None:
        return metadata_line

    if len(cookie_attempts) == 2:
        retry_cookies = cookie_attempts[1]
        if always_use_cookies:
            logger.info(
                "Cookie YouTube metadata request failed; retrying without cookies",
            )
        else:
            logger.info(
                "Plain YouTube metadata request failed; retrying with cookies file: %s",
                cookies_file,
            )
        return run_once(retry_cookies)

    return None


def get_youtube_channel_display_name(
    url: str,
    logger: logging.Logger,
    cookies_file: Path | None = None,
    always_use_cookies: bool = False,
) -> str | None:
    """Return a readable channel name for one video or channel URL."""
    metadata_line = _fetch_ytdlp_print_line(
        url,
        "%(channel)s\t%(uploader)s",
        logger,
        cookies_file,
        always_use_cookies,
    )
    if metadata_line is None:
        return None

    parts = metadata_line.split("\t")
    channel_name = parts[0] if parts else ""
    uploader_name = parts[1] if len(parts) > 1 else ""

    if _metadata_value_is_present(channel_name) and not looks_like_youtube_channel_id(
        channel_name,
    ):
        return channel_name.strip()
    if _metadata_value_is_present(uploader_name) and not looks_like_youtube_channel_id(
        uploader_name,
    ):
        return uploader_name.strip()
    return None


def get_youtube_channel_folder_name(
    url: str,
    logger: logging.Logger,
    cookies_file: Path | None = None,
    always_use_cookies: bool = False,
) -> str | None:
    """Return a stable channel folder name, preferring an ``@`` handle."""
    metadata_line = _fetch_ytdlp_print_line(
        url,
        "%(channel)s\t%(uploader_id)s",
        logger,
        cookies_file,
        always_use_cookies,
    )
    if metadata_line is None:
        return None

    parts = metadata_line.split("\t")
    channel_name = parts[0] if parts else ""
    uploader_id = parts[1] if len(parts) > 1 else ""

    if _metadata_value_is_present(uploader_id) and uploader_id.startswith("@"):
        handle_name = uploader_id[1:].strip()
        if handle_name and not looks_like_youtube_channel_id(handle_name):
            return handle_name
    if _metadata_value_is_present(channel_name) and not looks_like_youtube_channel_id(
        channel_name,
    ):
        return channel_name.strip()
    return None


def get_youtube_playlist_folder_name(
    url: str,
    logger: logging.Logger,
    cookies_file: Path | None = None,
    always_use_cookies: bool = False,
) -> str | None:
    """Return a readable YouTube playlist title for the output folder.

    The value comes from ``yt-dlp`` playlist metadata instead of the ``list=``
    identifier, which is usually an opaque ``PL...`` string. ``None`` means the
    caller should keep its existing URL-derived fallback.
    """
    metadata_line = _fetch_ytdlp_print_line(
        url,
        "%(playlist_title)s",
        logger,
        cookies_file,
        always_use_cookies,
    )
    if metadata_line is None:
        return None

    if not _metadata_value_is_present(metadata_line):
        return None

    playlist_title = metadata_line.strip()
    return playlist_title or None


class SourceKind(StrEnum):
    """What a queue source is, which decides how it is named and handled."""

    CHANNEL = "channel"
    PLAYLIST = "playlist"
    VIDEO = "video"


def source_kind(url: str) -> SourceKind:
    """Return whether a queue URL is a YouTube channel, a playlist, or one video."""
    if is_youtube_playlist(url):
        return SourceKind.PLAYLIST
    if is_channel_or_playlist(url):
        return SourceKind.CHANNEL
    return SourceKind.VIDEO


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


def get_source_display_name(
    url: str,
    logger: logging.Logger,
    cookies_file: Path | None = None,
    always_use_cookies: bool = False,
) -> SourceName | None:
    """Return the name a person knows a queue source by, and its author.

    One flat ``yt-dlp`` call reads the playlist-level fields, which are the
    channel's name for a channel URL (even on its ``/videos`` tab) and the
    playlist's title and owner for a playlist; for a single video the item's
    own title and channel are used. Examples: ``SourceName("YouTube", None)``,
    ``SourceName("Deep clean dreams", "YouTube")``.

    Returns
    -------
    SourceName | None
        ``None`` when ``yt-dlp`` could not tell, such as while YouTube is
        blocking requests. The caller keeps showing the URL then.
    """
    metadata_line = _fetch_ytdlp_print_line(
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
    name = _first_readable_value(name_fields)
    if name is None:
        return None
    return SourceName(name, _first_readable_value(author_fields))


def _first_readable_value(values: tuple[str, ...]) -> str | None:
    """Return the first value yt-dlp actually filled in, skipping raw channel IDs."""
    for value in values:
        if _metadata_value_is_present(value) and not looks_like_youtube_channel_id(
            value.strip()
        ):
            return value.strip()
    return None


def _metadata_value_is_present(raw_value: str) -> bool:
    """Return whether a ``yt-dlp`` field contains usable data.

    ``yt-dlp`` uses ``NA`` as its default placeholder when a template field is
    unavailable. Treat those placeholders as missing so callers can fall back to
    another field, such as ``upload_date`` when ``timestamp`` is unavailable.
    """
    normalized_value = raw_value.strip()
    return normalized_value not in YTDLP_MISSING_VALUE_PLACEHOLDERS


def _metadata_line_has_usable_value(metadata_line: str) -> bool:
    """Return whether a tab-delimited metadata line has any real value."""
    return any(_metadata_value_is_present(part) for part in metadata_line.split("\t"))


def is_old_enough(
    timestamp_raw: str,
    upload_date: str,
    min_channel_video_age_hours: int,
) -> bool | None:
    """Check whether a video meets the minimum age requirement.

    Returns:
        True if old enough, False if too new, None if age is unknown.
    """
    if min_channel_video_age_hours <= 0:
        return True

    if _metadata_value_is_present(timestamp_raw):
        try:
            timestamp = int(timestamp_raw)
            age_seconds = datetime.now(timezone.utc).timestamp() - timestamp
            return age_seconds >= min_channel_video_age_hours * 3600
        except ValueError:
            pass

    if _metadata_value_is_present(upload_date):
        try:
            upload_day = datetime.strptime(upload_date, "%Y%m%d").date()
            next_day_start = datetime.combine(
                upload_day + timedelta(days=1),
                datetime.min.time(),
                tzinfo=timezone.utc,
            )
            allowed_at = next_day_start + timedelta(
                hours=min_channel_video_age_hours,
            )
            return datetime.now(timezone.utc) >= allowed_at
        except ValueError:
            return None

    return None


def _is_channel_url(url_clean: str) -> bool:
    """Return whether a cleaned YouTube URL points at a channel-like source."""
    if not is_youtube_url(url_clean):
        return False
    path_parts = [part for part in urlparse(url_clean).path.split("/") if part]
    if not path_parts:
        return False
    first_part = path_parts[0]
    return first_part.startswith("@") or (
        first_part in {"c", "channel", "user"} and len(path_parts) >= 2
    )


def _channel_identity_part_count(path_parts: list[str]) -> int:
    """Return how many path parts identify a YouTube channel itself.

    YouTube supports several channel URL shapes. Handles use one path part, such
    as ``/@examplechannel``. Legacy routes use a route marker plus a name or ID,
    such as ``/c/name``, ``/channel/UC...``, or ``/user/name``. Parts after that
    identity select a channel tab, for example ``videos`` or ``streams``.
    """
    if not path_parts:
        return 0

    first_part = path_parts[0]
    if first_part.startswith("@"):
        return 1

    if first_part in {"c", "channel", "user"} and len(path_parts) >= 2:
        return 2

    return 0


def _channel_tab_expansion_url(url_clean: str) -> str:
    """Return the exact YouTube channel tab URL that should be expanded.

    A bare channel URL can include mixed tab content depending on the extractor
    and YouTube's current page layout. The downloader's safer default is the
    normal uploads tab. An explicit ``streams`` URL is preserved so the queue can
    monitor completed and current livestream entries separately from uploads.
    Unknown channel subpaths are treated like bare channels and redirected to
    ``videos`` because this downloader only supports the videos and streams
    source modes.
    """
    if not is_youtube_url(url_clean):
        return url_clean

    parsed = urlparse(url_clean)
    path_parts = [part for part in parsed.path.split("/") if part]
    identity_part_count = _channel_identity_part_count(path_parts)
    if identity_part_count == 0:
        return url_clean

    channel_identity_parts = path_parts[:identity_part_count]
    tab_part = ""
    if len(path_parts) > identity_part_count:
        tab_part = path_parts[identity_part_count].lower()

    selected_tab = tab_part if tab_part in YOUTUBE_CHANNEL_CONTENT_TABS else "videos"
    normalized_path = "/" + "/".join([*channel_identity_parts, selected_tab])
    normalized_parts = parsed._replace(path=normalized_path, query="", fragment="")
    return urlunparse(normalized_parts)


def _build_expansion_command(
    url_clean: str,
    channel_count: int,
    cookies_file: Path | None,
    *,
    full_playlist: bool = False,
) -> list[str]:
    """Build the ``yt-dlp`` command that lists a channel or playlist.

    Channels fetch extra entries because Shorts and fresh uploads can be
    filtered out before the service reaches the requested ``channel_count``.
    Playlists use the configured count directly because playlist order is the
    intended source order. When ``full_playlist`` is ``True`` for a playlist
    source, the command omits ``--playlist-end`` so every entry is listed.
    """
    is_channel = _is_channel_url(url_clean)
    expansion_url = _channel_tab_expansion_url(url_clean) if is_channel else url_clean
    fetch_count = channel_count * 6 if is_channel else channel_count
    command = [
        "yt-dlp",
        "--flat-playlist",
        "--extractor-args",
        "youtubetab:approximate_date",
        "--sleep-requests",
        "0.5",
        "--print",
        "%(url)s\t%(timestamp)s\t%(upload_date)s\t%(live_status)s",
    ]

    if cookies_file:
        command.extend(["--cookies", str(cookies_file)])

    if not (full_playlist and not is_channel):
        command.extend(["--playlist-end", str(fetch_count)])

    command.extend(["--", expansion_url])
    return command


class ExpandedEntry(NamedTuple):
    """One listed video from a channel or playlist.

    Each field is yt-dlp's raw text, and ``NA`` when yt-dlp has no value.
    Example line: ``https://www.youtube.com/watch?v=abc\t1765500000\t20251212\twas_live``.
    """

    video_url: str
    timestamp_raw: str
    upload_date: str
    live_status: str


def _split_expanded_entry(entry: str) -> ExpandedEntry:
    """Split one tab-delimited ``yt-dlp`` metadata line into useful fields."""
    parts = entry.split("\t") + [""] * 3
    return ExpandedEntry(*parts[:4])


def _filter_channel_entries(
    entries: list[str],
    channel_count: int,
    min_channel_video_age_hours: int,
    logger: logging.Logger,
) -> list[str]:
    """Keep the first old-enough non-Shorts channel videos from ``yt-dlp``.

    Unknown ages are allowed because ``yt-dlp`` metadata can be incomplete. A
    known too-new upload is skipped so SponsorBlock has time to collect
    matching segments before the downloader processes it. A stream that is
    live now, scheduled, or still processing is skipped too, so it does not
    take one of the ``channel_count`` places; a later run lists it again once
    it has finished.
    """
    video_urls: list[str] = []
    shorts_count = 0
    unfinished_stream_count = 0
    too_new_count = 0
    unknown_age_count = 0

    for entry in entries:
        video_url, timestamp_raw, upload_date, live_status = _split_expanded_entry(
            entry
        )

        if is_youtube_short_url(video_url):
            shorts_count += 1
            continue

        if is_unfinished_live_status(live_status):
            unfinished_stream_count += 1
            continue

        age_check = is_old_enough(
            timestamp_raw,
            upload_date,
            min_channel_video_age_hours,
        )
        if age_check is None:
            unknown_age_count += 1
        elif not age_check:
            too_new_count += 1
            continue

        video_urls.append(video_url)
        if len(video_urls) >= channel_count:
            break

    if shorts_count > 0:
        logger.info("Filtered out %s shorts", shorts_count)
    if unfinished_stream_count > 0:
        logger.info(
            "Skipped %s streams that are live, scheduled, or still processing",
            unfinished_stream_count,
        )
    if too_new_count > 0:
        logger.info(
            "Filtered out %s videos newer than %s hours",
            too_new_count,
            min_channel_video_age_hours,
        )
    if unknown_age_count > 0:
        logger.info("Allowed %s videos with unknown age", unknown_age_count)

    logger.info(
        "Found %s videos (excluding shorts and too-new videos)",
        len(video_urls),
    )
    return video_urls


def _expand_channel_or_playlist_once(
    url_clean: str,
    channel_count: int,
    min_channel_video_age_hours: int,
    logger: logging.Logger,
    cookies_for_attempt: Path | None,
    *,
    full_playlist: bool = False,
) -> list[str] | None:
    """Run one channel/playlist expansion attempt and return video URLs on success."""
    command = _build_expansion_command(
        url_clean,
        channel_count,
        cookies_for_attempt,
        full_playlist=full_playlist,
    )
    expansion_timeout_seconds = (
        FULL_PLAYLIST_EXPANSION_TIMEOUT_SECONDS
        if full_playlist and not _is_channel_url(url_clean)
        else YTDLP_METADATA_TIMEOUT_SECONDS
    )
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=expansion_timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.error("Timeout expanding URL: %s", url_clean)
        return None

    if result.returncode != 0:
        logger.error(f"Failed to expand URL: {result.stderr}")
        return None

    raw_entries = [line.strip() for line in result.stdout.split("\n") if line.strip()]
    all_entries = [
        entry
        for entry in raw_entries
        if is_supported_media_url(_split_expanded_entry(entry).video_url)
    ]
    logger.info("Fetched %s usable entries from channel/playlist", len(all_entries))
    if not all_entries:
        logger.warning("yt-dlp returned no usable entries for %s", url_clean)
        return None

    if _is_channel_url(url_clean):
        return _filter_channel_entries(
            all_entries,
            channel_count,
            min_channel_video_age_hours,
            logger,
        )

    # Keep playlist order and ignore the extra fields used for age checks. Slice
    # defensively in case an extractor ignores `--playlist-end`.
    playlist_entries = all_entries if full_playlist else all_entries[:channel_count]
    video_urls = [_split_expanded_entry(entry).video_url for entry in playlist_entries]
    logger.info("Found %s videos", len(video_urls))
    return video_urls


def expand_channel_or_playlist(
    url: str,
    channel_count: int,
    min_channel_video_age_hours: int,
    logger: logging.Logger,
    cookies_file: Path | None = None,
    always_use_cookies: bool = False,
    *,
    full_playlist: bool = False,
) -> list[str]:
    """Turn one YouTube source into ordered direct video URLs.

    Parameters
    ----------
    url:
        YouTube channel or playlist URL.
    channel_count:
        Maximum accepted entries unless ``full_playlist`` is true.
    min_channel_video_age_hours:
        Minimum known age for channel uploads.
    logger:
        Destination for filtering, retry, and failure messages.
    cookies_file:
        Optional Netscape-format cookie file.
    always_use_cookies:
        Whether to try authenticated metadata before a plain request.
    full_playlist:
        Whether a playlist should be expanded without the configured cap.

    Returns
    -------
    list[str]
        Ordered direct video URLs, or an empty list after failed attempts.
    """
    url_clean = url.rstrip("/")
    logger.info(f"Expanding: {url_clean}")

    try:
        cookie_attempts = _youtube_cookie_attempts(
            url_clean,
            cookies_file,
            always_use_cookies,
        )
        first_attempt_cookies = cookie_attempts[0]
        video_urls = _expand_channel_or_playlist_once(
            url_clean,
            channel_count,
            min_channel_video_age_hours,
            logger,
            first_attempt_cookies,
            full_playlist=full_playlist,
        )
        if video_urls is not None:
            return video_urls

        if len(cookie_attempts) == 2:
            retry_cookies = cookie_attempts[1]
            if always_use_cookies:
                logger.info(
                    "Cookie YouTube expansion failed; retrying without cookies",
                )
            else:
                logger.info(
                    "Plain YouTube expansion failed; retrying with cookies file: %s",
                    cookies_file,
                )
            retry_video_urls = _expand_channel_or_playlist_once(
                url_clean,
                channel_count,
                min_channel_video_age_hours,
                logger,
                retry_cookies,
                full_playlist=full_playlist,
            )
            if retry_video_urls is not None:
                return retry_video_urls

        return []

    except subprocess.TimeoutExpired:
        logger.error(f"Timeout expanding URL: {url}")
        return []
    except Exception as exc:
        logger.error(f"Error expanding URL: {exc}")
        return []


def _get_video_metadata_once(
    url: str,
    logger: logging.Logger,
    cookies_for_attempt: Path | None,
) -> tuple[str, str] | None:
    """Fetch one video's date fields without downloading it."""
    cmd = [
        "yt-dlp",
        "--flat-playlist",
        "--print",
        "%(timestamp)s\t%(upload_date)s",
        "--sleep-requests",
        "0.5",
    ]
    if cookies_for_attempt:
        cmd.extend(["--cookies", str(cookies_for_attempt)])
    cmd.extend(["--", url])

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=YTDLP_METADATA_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.warning("get_video_metadata timed out for %s", url)
        return None
    if result.returncode == 0 and result.stdout.strip():
        first_line = result.stdout.strip().splitlines()[0]
        parts = first_line.split("\t")
        timestamp_raw = parts[0] if parts else ""
        upload_date = parts[1] if len(parts) > 1 else ""
        if _metadata_value_is_present(timestamp_raw) or _metadata_value_is_present(
            upload_date
        ):
            return timestamp_raw, upload_date

    logger.warning("get_video_metadata failed for %s: %s", url, result.stderr)
    return None


def get_video_metadata(
    url: str,
    logger: logging.Logger,
    cookies_file: Path | None = None,
    always_use_cookies: bool = False,
) -> tuple[str, str] | None:
    """Fetch ``(timestamp_raw, upload_date)`` for one video with ``yt-dlp``.

    Parameters
    ----------
    url:
        Direct YouTube video URL.
    logger:
        Destination for retry and failure messages.
    cookies_file:
        Optional Netscape-format cookie file.
    always_use_cookies:
        Whether to try authenticated metadata before a plain request.

    Returns
    -------
    tuple[str, str] | None
        Raw Unix timestamp and ``YYYYMMDD`` upload date, or ``None`` when both
        metadata attempts fail so callers can treat age as unknown.
    """
    try:
        cookie_attempts = _youtube_cookie_attempts(
            url,
            cookies_file,
            always_use_cookies,
        )
        first_attempt_cookies = cookie_attempts[0]
        metadata = _get_video_metadata_once(url, logger, first_attempt_cookies)
        if metadata is not None:
            return metadata

        if len(cookie_attempts) == 2:
            retry_cookies = cookie_attempts[1]
            if always_use_cookies:
                logger.info(
                    "Cookie YouTube metadata request failed; retrying without cookies",
                )
            else:
                logger.info(
                    "Plain YouTube metadata request failed; retrying with cookies file: %s",
                    cookies_file,
                )
            return _get_video_metadata_once(url, logger, retry_cookies)

        return None
    except subprocess.TimeoutExpired:
        logger.warning("get_video_metadata timed out for %s", url)
        return None
    except Exception as exc:
        logger.warning("get_video_metadata error for %s: %s", url, exc)
        return None
