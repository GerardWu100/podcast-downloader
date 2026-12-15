"""Coordinate downloads, saved URL history, and activity messages."""

from __future__ import annotations

import fcntl
import logging
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from ..config import (
    DEFAULT_CHANNEL_VIDEO_COUNT,
    DEFAULT_COOKIE_EXPIRY_WARNING_DAYS,
    DEFAULT_DOWNLOAD_TIMEOUT_SECONDS,
    DEFAULT_MAX_DOWNLOAD_ATTEMPTS,
    DEFAULT_NORMALIZE_VOLUME,
    DEFAULT_VOLUME_TARGET_LUFS,
    DEFAULT_YOUTUBE_PLAYER_CLIENT,
    DEFAULT_YTDLP_VERBOSE,
)
from ..cookie_file import describe_cookie_file
from ..log_timezone import LOG_TIME_ZONE, OPERATOR_LOG_TIMESTAMP_FORMAT, local_now
from ..media.rumble import expand_rumble_channel, is_rumble_channel_url
from ..media.sources import SourceKind, is_channel_or_playlist, source_kind
from ..media.urls import is_supported_media_url
from ..media.youtube import (
    expand_channel_or_playlist,
    get_video_metadata,
    get_youtube_channel_display_name,
    get_youtube_channel_folder_name,
    get_youtube_playlist_folder_name,
    is_old_enough,
    is_youtube_playlist,
    is_youtube_short_url,
    is_youtube_url,
    looks_like_youtube_channel_id,
    normalize_youtube_url,
)
from ..notifications.apprise_client import AppriseNotifier
from ..run_report import RunFacts, build_run_alert
from ..state.activity_store import ActivityLogStore, activity_log_file_for
from ..state.archive_store import ArchiveStore
from ..state.bypass_store import BypassStore
from ..state.failed_download_store import (
    FAILED_DOWNLOADS_FILE_NAME,
    FailedDownloadStore,
)
from ..state.file_locks import locked_text_file
from ..state.queue_store import QueueStore
from ..state.source_map_store import SOURCE_FOLDERS_FILE_NAME, SourceMapStore
from .audio_metadata import AudioMetadataWriter
from .ytdlp_client import (
    AudioSnapshot,
    YtDlpClient,
    YtDlpResult,
    shorten_to_one_line,
)

FALLBACK_SINGLE_DOWNLOAD_FOLDER = "singles"
INTERMEDIATE_ROOT_TEMP_SUFFIXES = (
    ".part",
    ".ytdl",
    ".frag",
    ".temp",
    ".download",
    ".tmp",
)
INVALID_FOLDER_CHARACTER_PATTERN = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
# Keep three older five-megabyte log files so diagnostics do not grow forever.
LOG_FILE_MAX_BYTES = 5 * 1024 * 1024
LOG_FILE_BACKUP_COUNT = 3
# Activity-feed prefix for a stream skipped because it is not finished. The
# queue page's ACTIVITY_KINDS list labels lines that start with it.
STREAM_NOT_FINISHED_EVENT_PREFIX = "Stream not finished: "


@dataclass(frozen=True)
class DownloadTarget:
    """Concrete video URL plus the output folder policy for that attempt.

    Attributes
    ----------
    video_url:
        Direct media URL passed to ``yt-dlp``.
    output_dir:
        Folder where the finished MP3 should be published.
    use_archive:
        Whether ``downloaded_urls.txt`` should be checked and updated. This is
        true for videos expanded from channels and playlists, and false for
        direct one-off video URLs.
    """

    video_url: str
    output_dir: Path
    use_archive: bool


def _partial_output_from_timeout(timeout_error: subprocess.TimeoutExpired) -> str:
    """Return whatever a killed ``yt-dlp`` process had written before the kill.

    ``TimeoutExpired`` carries the captured streams, but they may be missing or
    still raw bytes depending on how the process was launched, so both cases
    are normalized to text here.

    Parameters
    ----------
    timeout_error:
        Exception raised when an attempt exceeded its wall-clock limit.

    Returns
    -------
    str
        Combined standard error and standard output, stripped. Empty when the
        process produced nothing.
    """

    def as_text(stream: bytes | str | None) -> str:
        if stream is None:
            return ""
        if isinstance(stream, bytes):
            return stream.decode("utf-8", errors="replace")
        return stream

    combined = f"{as_text(timeout_error.stderr)}\n{as_text(timeout_error.stdout)}"
    return combined.strip()


class PodcastDownloadService:
    """Run downloads and keep the queue and history files consistent."""

    def __init__(
        self,
        urls_file: Path,
        downloads_dir: Path,
        intermediate_dir: Path | None = None,
        channel_count: int = DEFAULT_CHANNEL_VIDEO_COUNT,
        log_file: Path | None = None,
        downloaded_urls_file: Path | None = None,
        min_channel_video_age_hours: int = 24,
        delay_seconds: float = 2.0,
        retention_days: int = 30,
        cookies_file: Path | None = None,
        always_use_cookies: bool = False,
        bypass_age_check_file: Path | None = None,
        download_timeout_seconds: int = DEFAULT_DOWNLOAD_TIMEOUT_SECONDS,
        youtube_player_client: str = DEFAULT_YOUTUBE_PLAYER_CLIENT,
        ytdlp_verbose: bool = DEFAULT_YTDLP_VERBOSE,
        normalize_volume: bool = DEFAULT_NORMALIZE_VOLUME,
        volume_target_lufs: float = DEFAULT_VOLUME_TARGET_LUFS,
        cookie_expiry_warning_days: int = DEFAULT_COOKIE_EXPIRY_WARNING_DAYS,
        max_download_attempts: int = DEFAULT_MAX_DOWNLOAD_ATTEMPTS,
        notifier: AppriseNotifier | None = None,
        ytdlp_client: YtDlpClient | None = None,
    ) -> None:
        """Create a downloader service for one queue/archive location.

        Parameters
        ----------
        urls_file:
            Queue file containing direct media URLs and monitored YouTube
            channel/playlist URLs.
        downloads_dir:
            Folder where finished MP3 files are published for playback libraries.
        intermediate_dir:
            Scratch folder where ``yt-dlp`` and the metadata pass write files
            before they are moved into ``downloads_dir``. Defaults to
            ``downloads_dir`` when omitted so tests and one-off callers keep
            working without an extra path.
        channel_count:
            Number of old-enough non-Shorts videos to pull from each channel.
        log_file:
            Detailed runtime log. ``activity.log`` is derived from this path.
        downloaded_urls_file:
            Archive for expanded channel/playlist video URLs that succeeded.
        min_channel_video_age_hours:
            Minimum age gate for YouTube videos when metadata is known.
        delay_seconds:
            Sleep between queued downloads to avoid hammering the remote site.
        retention_days:
            Number of days to keep MP3 files, measured from the embedded
            download-date metadata written after a successful download.
        cookies_file:
            Optional cookies file passed to ``yt-dlp``.
        always_use_cookies:
            When true, pass ``cookies_file`` on the first YouTube ``yt-dlp`` call.
            When false, try without cookies first and retry once with the file.
        bypass_age_check_file:
            One-shot file of direct YouTube videos allowed to skip the age gate.
        download_timeout_seconds:
            Wall-clock limit for one ``yt-dlp`` attempt, covering the download
            and the MP3 extraction that follows it.
        youtube_player_client:
            YouTube player API ``yt-dlp`` requests stream URLs from. An empty
            string leaves the choice to ``yt-dlp``.
        ytdlp_verbose:
            When true, run every ``yt-dlp`` attempt with ``-v``. Retry attempts
            are verbose either way.
        normalize_volume:
            When true, bring every episode to ``volume_target_lufs`` while it
            is converted to MP3, so sources play at the same level.
        volume_target_lufs:
            Target integrated loudness in LUFS for ``normalize_volume``.
        cookie_expiry_warning_days:
            How many days before the YouTube sign-in expires to start warning
            after a run. Zero turns the warning off; an expired file is always
            reported.
        max_download_attempts:
            Failed attempts after which a video is dropped. Only failures that
            blame the video count; blocks and network errors do not.
        notifier:
            Optional Apprise sender. Each failure is pushed to it so problems
            surface without anyone opening the web UI. ``None`` disables
            notifications entirely.
        """
        self.urls_file = urls_file
        self.downloads_dir = downloads_dir
        self.intermediate_dir = intermediate_dir or downloads_dir
        self.channel_count = channel_count
        self.log_file = log_file or (urls_file.parent / "download.log")
        self.activity_log_file = activity_log_file_for(self.log_file)
        self.activity_store = ActivityLogStore(self.activity_log_file)
        self.downloaded_urls_file = downloaded_urls_file or (
            urls_file.parent / "downloaded_urls.txt"
        )
        self.min_channel_video_age_hours = max(0, min_channel_video_age_hours)
        self.delay_seconds = max(0.0, delay_seconds)
        self.retention_days = max(1, retention_days)
        self.cookies_file = cookies_file
        self.always_use_cookies = always_use_cookies
        self.download_timeout_seconds = download_timeout_seconds
        self.youtube_player_client = youtube_player_client
        self.ytdlp_verbose = ytdlp_verbose
        self.normalize_volume = normalize_volume
        self.volume_target_lufs = volume_target_lufs
        self.cookie_expiry_warning_days = cookie_expiry_warning_days
        self.max_download_attempts = max(1, max_download_attempts)
        self.notifier = notifier
        self.bypass_age_check_file = bypass_age_check_file or (
            urls_file.parent / "bypass_age_check_urls.txt"
        )
        # Stores own file formats and locking. This service only coordinates
        # their updates around each download attempt.
        self.queue_store = QueueStore(self.urls_file, logging.getLogger("queue"))
        self.archive_store = ArchiveStore(
            self.downloaded_urls_file, logging.getLogger("archive")
        )
        self.bypass_store = BypassStore(
            self.bypass_age_check_file,
            logging.getLogger("bypass"),
        )
        self.failed_download_store = FailedDownloadStore(
            self.downloaded_urls_file.with_name(FAILED_DOWNLOADS_FILE_NAME)
        )
        self.audio_metadata_writer = AudioMetadataWriter(
            run_command=lambda command, **kwargs: subprocess.run(command, **kwargs),
        )

        # One service instance serves one CLI run. Remembering each source's
        # folder keeps retention, expansion, and publishing on the same folder
        # even if a later lookup of the same name fails, and avoids repeating
        # the network call behind channel-ID and playlist names.
        self._source_folder_name_by_url: dict[str, str] = {}
        # Names that needed a lookup are also saved to disk, so a lookup that
        # fails on a later run cannot move a podcast to an ID-named folder.
        self.source_folder_store = SourceMapStore(
            self.downloaded_urls_file.with_name(SOURCE_FOLDERS_FILE_NAME)
        )

        self._setup_logging()
        self.ytdlp_client = ytdlp_client or YtDlpClient(
            cookies_file=self.cookies_file,
            always_use_cookies=self.always_use_cookies,
            logger=self.logger,
            run_command=lambda command, **kwargs: subprocess.run(command, **kwargs),
            download_timeout_seconds=self.download_timeout_seconds,
            youtube_player_client=self.youtube_player_client,
            verbose=self.ytdlp_verbose,
            normalize_volume=self.normalize_volume,
            volume_target_lufs=self.volume_target_lufs,
        )

        if self.cookies_file:
            cookie_mode = "always" if self.always_use_cookies else "fallback"
            self.logger.info(
                "Using cookies file (%s mode): %s",
                cookie_mode,
                self.cookies_file,
            )

    def _sanitize_download_folder_name(self, raw_name: str) -> str:
        """Return a folder name that is safe to use on the filesystem."""
        decoded_name = unquote(raw_name).strip()
        decoded_name = decoded_name.removeprefix("@")

        without_handle_prefix = decoded_name
        collapsed_whitespace = re.sub(r"\s+", "-", without_handle_prefix)
        safe_name = INVALID_FOLDER_CHARACTER_PATTERN.sub("-", collapsed_whitespace)
        safe_name = safe_name.strip(" .-_")
        return safe_name or FALLBACK_SINGLE_DOWNLOAD_FOLDER

    def _source_folder_name(self, source_url: str) -> str:
        """Return the direct child folder name for one queue source, once per run."""
        cached_folder_name = self._source_folder_name_by_url.get(source_url)
        if cached_folder_name is None:
            cached_folder_name = self._resolve_source_folder_name(source_url)
            self._source_folder_name_by_url[source_url] = cached_folder_name
        return cached_folder_name

    def _resolve_source_folder_name(self, source_url: str) -> str:
        """Derive the direct child folder name used for one queue source."""
        if not is_channel_or_playlist(source_url):
            return FALLBACK_SINGLE_DOWNLOAD_FOLDER

        parsed = urlparse(source_url)
        query_values = parse_qs(parsed.query)
        playlist_id = query_values.get("list", [""])[0]
        if playlist_id:
            saved_folder_name = self.source_folder_store.value_for(source_url)
            if isinstance(saved_folder_name, str) and saved_folder_name:
                return saved_folder_name
            playlist_name = get_youtube_playlist_folder_name(
                source_url,
                self.logger,
                self.cookies_file,
                self.always_use_cookies,
            )
            if playlist_name:
                folder_name = self._sanitize_download_folder_name(playlist_name)
                self.source_folder_store.remember(source_url, folder_name)
                return folder_name
            # Not saved, so a later run whose lookup works can still pick the
            # readable name.
            return self._sanitize_download_folder_name(playlist_id)

        path_parts = [part for part in parsed.path.split("/") if part]
        if path_parts and path_parts[0].startswith("@"):
            folder_name = self._sanitize_download_folder_name(path_parts[0])
        elif len(path_parts) >= 2 and path_parts[0] in {"c", "channel", "user"}:
            folder_name = self._sanitize_download_folder_name(path_parts[1])
        elif path_parts:
            folder_name = self._sanitize_download_folder_name(path_parts[-1])
        else:
            hostname = parsed.hostname or "source"
            folder_name = self._sanitize_download_folder_name(hostname)

        if looks_like_youtube_channel_id(folder_name):
            saved_folder_name = self.source_folder_store.value_for(source_url)
            if isinstance(saved_folder_name, str) and saved_folder_name:
                return saved_folder_name
            resolved_name = get_youtube_channel_folder_name(
                source_url,
                self.logger,
                self.cookies_file,
                self.always_use_cookies,
            )
            if resolved_name:
                folder_name = self._sanitize_download_folder_name(resolved_name)
                self.source_folder_store.remember(source_url, folder_name)

        return folder_name

    def _download_output_dir_for_source(self, source_url: str) -> Path:
        """Return the output folder for one monitored source."""
        folder_name = self._source_folder_name(source_url)
        return self.downloads_dir / folder_name

    def _uses_separate_intermediate_dir(self) -> bool:
        """Return whether the temporary and final folders differ."""
        return self.intermediate_dir.resolve() != self.downloads_dir.resolve()

    def _publish_audio_files_to_output_dir(
        self,
        intermediate_audio_files: list[Path],
        final_output_dir: Path,
    ) -> list[Path]:
        """Move tagged MP3 files from temporary storage into the library."""
        if not intermediate_audio_files:
            return []

        final_output_dir.mkdir(parents=True, exist_ok=True)
        if not self._uses_separate_intermediate_dir():
            return intermediate_audio_files

        published_files: list[Path] = []
        for intermediate_file in intermediate_audio_files:
            destination_file = final_output_dir / intermediate_file.name
            shutil.move(str(intermediate_file), str(destination_file))
            published_files.append(destination_file)

        return published_files

    def _delete_intermediate_file(self, file_path: Path) -> None:
        """Delete one temporary file and report a failure if removal fails."""
        try:
            file_path.unlink()
        except OSError as exc:
            self.logger.warning(
                "Could not delete temporary file %s: %s",
                file_path,
                exc,
            )

    def _delete_non_mp3_files_in_tree(self, work_dir: Path) -> None:
        """Remove every non-MP3 file under one work folder."""
        if not work_dir.exists():
            return

        for candidate_file in work_dir.rglob("*"):
            if not candidate_file.is_file():
                continue
            if candidate_file.suffix.lower() == ".mp3":
                continue
            self._delete_intermediate_file(candidate_file)

    def _delete_work_dir_files_except(
        self,
        work_dir: Path,
        preserved_paths: set[Path],
    ) -> None:
        """Remove temporary files while keeping selected paths."""
        if not work_dir.exists():
            return

        for candidate_path in sorted(work_dir.rglob("*"), reverse=True):
            if candidate_path.is_file():
                if candidate_path.resolve() in preserved_paths:
                    continue
                self._delete_intermediate_file(candidate_path)
                continue

            if candidate_path.is_dir() and candidate_path != work_dir:
                try:
                    candidate_path.rmdir()
                except OSError:
                    continue

    def _cleanup_intermediate_work_dir(
        self,
        work_dir: Path,
        *,
        preserve_mp3_files: list[Path] | None = None,
    ) -> None:
        """Clean a work folder after an attempt finishes.

        When ``preserve_mp3_files`` is set, keep those MP3 paths for a later
        metadata retry and delete every other file in the work folder. When it
        is omitted and ``intermediate_dir`` is separate from ``downloads_dir``,
        delete the entire work folder. In the legacy single-tree layout, delete
        only non-MP3 artifacts so finished MP3 files remain in place.
        """
        if not work_dir.exists():
            return

        if preserve_mp3_files is not None:
            preserved_paths = {
                mp3_path.resolve()
                for mp3_path in preserve_mp3_files
                if mp3_path.exists()
            }
            self._delete_work_dir_files_except(work_dir, preserved_paths)
            return

        if not self._uses_separate_intermediate_dir():
            self._delete_non_mp3_files_in_tree(work_dir)
            return

        try:
            shutil.rmtree(work_dir)
        except OSError as exc:
            self.logger.warning(
                "Could not delete intermediate work directory %s: %s",
                work_dir,
                exc,
            )

    def _cleanup_intermediate_root_temp_files(self) -> None:
        """Remove stale ``yt-dlp`` temporary files from the intermediate root."""
        if not self._uses_separate_intermediate_dir():
            return
        if not self.intermediate_dir.is_dir():
            return

        for candidate_file in self.intermediate_dir.iterdir():
            if not candidate_file.is_file():
                continue
            if candidate_file.suffix.lower() not in INTERMEDIATE_ROOT_TEMP_SUFFIXES:
                continue
            self._delete_intermediate_file(candidate_file)

    def _finalize_intermediate_cleanup(
        self,
        work_dir: Path,
        *,
        preserve_mp3_files: list[Path] | None = None,
    ) -> None:
        """Clean the work folder and intermediate root after an attempt."""
        self._cleanup_intermediate_work_dir(
            work_dir,
            preserve_mp3_files=preserve_mp3_files,
        )
        self._cleanup_intermediate_root_temp_files()

    def _retention_channel_output_dirs(self, urls: list[str]) -> set[Path]:
        """Return output folders eligible for retention cleanup."""
        retention_dirs: set[Path] = set()
        for url in urls:
            # "/channel/" with no ID is not a channel. It resolves to the
            # singles folder, which retention must never touch.
            if source_kind(url) is SourceKind.CHANNEL:
                retention_dirs.add(self._download_output_dir_for_source(url))

        return retention_dirs

    def _format_download_date_metadata(self, download_timestamp: float) -> str:
        """Format a POSIX timestamp as a Toronto timezone-aware ISO string."""
        local_download_time = datetime.fromtimestamp(
            download_timestamp,
            tz=LOG_TIME_ZONE,
        )
        return local_download_time.isoformat()

    def _write_audio_download_date_metadata(
        self,
        audio_file: Path,
        download_date_metadata: str,
        source_url_metadata: str,
        channel_display_name: str | None = None,
    ) -> None:
        """Write local download-date and source URL metadata into one MP3 file."""
        self.audio_metadata_writer.write_download_metadata(
            audio_file,
            download_date_metadata,
            source_url_metadata,
            channel_display_name=channel_display_name,
        )

    def _stamp_audio_files_with_download_time(
        self,
        audio_files: list[Path],
        source_url_metadata: str,
    ) -> None:
        """Stamp changed MP3 files with local completion time and source URL."""
        download_timestamp = time.time()
        download_date_metadata = self._format_download_date_metadata(download_timestamp)
        channel_display_name = None
        if is_youtube_url(source_url_metadata):
            channel_display_name = get_youtube_channel_display_name(
                source_url_metadata,
                self.logger,
                self.cookies_file,
                self.always_use_cookies,
            )
        for audio_file in audio_files:
            self._write_audio_download_date_metadata(
                audio_file,
                download_date_metadata,
                source_url_metadata,
                channel_display_name=channel_display_name,
            )

    def _setup_logging(self) -> None:
        """Send logs to both the detailed file log and the terminal."""

        class TorontoLogFormatter(logging.Formatter):
            """Format ``download.log`` timestamps in the shared operator timezone."""

            def formatTime(
                self,
                record: logging.LogRecord,
                datefmt: str | None = None,
            ) -> str:
                log_time = datetime.fromtimestamp(record.created, tz=LOG_TIME_ZONE)
                if datefmt:
                    return log_time.strftime(datefmt)
                return log_time.isoformat()

        file_formatter = TorontoLogFormatter(
            "[%(asctime)s] %(levelname)s: %(message)s",
            datefmt=OPERATOR_LOG_TIMESTAMP_FORMAT,
        )

        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        # This log can run unattended for months, and the web UI reads it every
        # 15 seconds. Rotation keeps both disk use and reads bounded.
        file_handler = RotatingFileHandler(
            self.log_file,
            maxBytes=LOG_FILE_MAX_BYTES,
            backupCount=LOG_FILE_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setFormatter(file_formatter)
        file_handler.setLevel(logging.DEBUG)

        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)

        self.logger = logging.getLogger("PodcastDownloader")
        self.logger.setLevel(logging.DEBUG)

        for handler in list(self.logger.handlers):
            self.logger.removeHandler(handler)
            handler.close()

        self.logger.propagate = False
        self.logger.addHandler(file_handler)
        self.logger.addHandler(console_handler)

    @property
    def downloaded_urls(self) -> set[str]:
        """Return expanded URLs that already finished successfully.

        The archive file is shared across downloader processes and service
        objects, so this reads from disk on every access rather than caching.
        Callers that need the set to stay stable should bind it to a local.
        """
        return self.archive_store.load()

    def _record_activity(self, message: str) -> None:
        """Append one concise browser-facing activity event."""
        try:
            self.activity_store.write_event(message)
        except OSError as exc:
            self.logger.warning("Could not write activity log: %s", exc)

    def _record_failure(self, video_url: str, reason: str) -> None:
        """Record a failure in the browser feed together with its cause.

        Without the cause, a timeout, an HTTP 403, and a publishing error all
        read as the same line, and the only way to tell them apart is to open
        ``download.log``.
        """
        short_reason = shorten_to_one_line(reason)
        if short_reason:
            self._record_activity(f"Failed: {video_url} - {short_reason}")
        else:
            self._record_activity(f"Failed: {video_url}")
        self._notify_failure(video_url, short_reason)

    def _notify_if_run_needs_attention(self, facts: RunFacts) -> None:
        """Send one message when a finished run looks wrong, and none when it does not.

        Silence is the point. A run that worked sends nothing, so an alert that
        does arrive means something, and the notification channel stays worth
        reading.

        Parameters
        ----------
        facts:
            What the finished run did.
        """
        if self.notifier is None or not self.notifier.settings.is_ready():
            return

        alert = build_run_alert(
            facts,
            describe_cookie_file(self.cookies_file),
            now=local_now(),
            cookie_warning_days=self.cookie_expiry_warning_days,
        )
        if alert is None:
            return

        self._record_activity(f"Needs attention: {alert.summary}")
        result = self.notifier.send(alert.title, alert.body)
        if not result.ok:
            self.logger.warning("Could not send the run alert: %s", result.detail)

    def _notify_failure(self, video_url: str, reason: str) -> None:
        """Push one failure to Apprise when notifications are configured.

        A notification problem must never become a download problem, so this
        reports delivery failures to the log and returns either way.
        """
        if self.notifier is None or not self.notifier.settings.is_ready():
            return
        result = self.notifier.notify_download_failure(video_url, reason)
        if not result.ok:
            self.logger.error("Could not send failure notification: %s", result.detail)

    def _read_audio_download_date_metadata(self, audio_file: Path) -> str | None:
        """Read the embedded MP3 date metadata written at download completion."""
        return self._read_audio_metadata_tag(audio_file, "date")

    def _read_audio_source_url_metadata(self, audio_file: Path) -> str | None:
        """Read the embedded source URL stored in the MP3 comment metadata."""
        return self._read_audio_metadata_tag(audio_file, "comment")

    def _read_audio_metadata_tag(self, audio_file: Path, tag_name: str) -> str | None:
        """Read one embedded MP3 format tag using ``ffprobe``."""
        command = [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            f"format_tags={tag_name}",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(audio_file),
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except Exception as exc:
            self.logger.warning(
                "Could not read MP3 %s metadata for %s: %s",
                tag_name,
                audio_file,
                exc,
            )
            return None

        if result.returncode != 0:
            error_text = result.stderr.strip()
            if error_text:
                self.logger.warning(
                    "Could not read MP3 %s metadata for %s: %s",
                    tag_name,
                    audio_file,
                    error_text,
                )
            return None

        metadata_value = result.stdout.strip()
        return metadata_value or None

    def _parse_download_date_metadata(self, metadata_value: str) -> datetime | None:
        """Parse an embedded MP3 date tag into a comparable datetime."""
        normalized_value = metadata_value.strip()
        if not normalized_value:
            return None

        try:
            parsed_datetime = datetime.fromisoformat(normalized_value)
        except ValueError:
            return None

        if parsed_datetime.tzinfo is None:
            return parsed_datetime.astimezone()

        return parsed_datetime

    def _delete_expired_audio_files(
        self,
        current_time: datetime | None = None,
        retention_dirs: set[Path] | None = None,
    ) -> list[Path]:
        """Delete channel MP3 files older than the configured retention window.

        The age is measured from the embedded audio ``date`` metadata that this
        downloader writes after completion. Only MP3 files inside active
        YouTube channel output folders are eligible. Files with missing date or
        source URL metadata are left in place so cleanup can also remove the
        matching entry from ``downloaded_urls.txt``.
        """
        reference_time = current_time or datetime.now(LOG_TIME_ZONE)
        normalized_retention_dirs = {path.resolve() for path in retention_dirs or set()}
        if not normalized_retention_dirs:
            return []

        deleted_files: list[Path] = []
        # Only direct children of channel folders are eligible, so list those
        # folders instead of walking the whole library.
        candidate_audio_files = sorted(
            audio_file
            for retention_dir in normalized_retention_dirs
            if retention_dir.is_dir()
            for audio_file in retention_dir.glob("*.mp3")
        )

        for audio_file in candidate_audio_files:
            metadata_value = self._read_audio_download_date_metadata(audio_file)
            if metadata_value is None:
                self.logger.info(
                    "Skipping retention cleanup for %s because download date metadata is missing",
                    audio_file,
                )
                continue

            download_datetime = self._parse_download_date_metadata(metadata_value)
            if download_datetime is None:
                self.logger.info(
                    "Skipping retention cleanup for %s because download date metadata is invalid: %s",
                    audio_file,
                    metadata_value,
                )
                continue

            comparable_reference_time = reference_time
            if download_datetime.tzinfo is not None and reference_time.tzinfo is None:
                comparable_reference_time = reference_time.astimezone()
            elif download_datetime.tzinfo is None and reference_time.tzinfo is not None:
                download_datetime = download_datetime.astimezone()

            expiration_cutoff = comparable_reference_time - timedelta(
                days=self.retention_days
            )
            if download_datetime >= expiration_cutoff:
                continue

            source_url = self._read_audio_source_url_metadata(audio_file)
            if source_url is None:
                self.logger.info(
                    "Skipping retention cleanup for %s because source URL metadata is missing",
                    audio_file,
                )
                continue

            try:
                audio_file.unlink()
            except OSError as exc:
                self.logger.warning(
                    "Could not delete expired MP3 %s: %s",
                    audio_file,
                    exc,
                )
                continue

            # The archive entry stays. Expansion keeps returning a channel's
            # newest videos however old they are, so removing it would download
            # a quiet channel's latest episode again every retention period.
            deleted_files.append(audio_file)
            self.logger.info("Deleted expired MP3: %s", audio_file)
            self._record_activity(f"Deleted expired MP3: {audio_file.name}")

        return deleted_files

    def _run_retention_cleanup(self, retention_dirs: set[Path]) -> None:
        """Run best-effort retention cleanup after a download cycle."""
        try:
            deleted_files = self._delete_expired_audio_files(
                retention_dirs=retention_dirs,
            )
        except Exception as exc:
            self.logger.warning("Retention cleanup failed: %s", exc)
            return

        if deleted_files:
            self._record_activity(
                f"Retention cleanup deleted {len(deleted_files)} MP3(s)"
            )

    def _check_ytdlp(self) -> bool:
        """Return whether the ``yt-dlp`` command is available."""
        try:
            result = subprocess.run(
                ["yt-dlp", "--version"],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode == 0:
                self.logger.info("yt-dlp version: %s", result.stdout.strip())
                return True
            return False
        except FileNotFoundError:
            return False

    def _work_dir_for_final_output_dir(self, final_output_dir: Path) -> Path:
        """Map a library folder to the matching scratch folder."""
        if not self._uses_separate_intermediate_dir():
            return final_output_dir

        try:
            relative_path = final_output_dir.relative_to(self.downloads_dir)
        except ValueError:
            return self.intermediate_dir / final_output_dir.name

        return self.intermediate_dir / relative_path

    def _run_ytdlp(
        self,
        url: str,
        work_dir: Path | None = None,
    ) -> YtDlpResult:
        """Run the injected client and return its complete typed result.

        Parameters
        ----------
        url:
            Direct media URL to download.
        work_dir:
            Source-scoped scratch directory. When omitted, use the fallback
            folder for direct one-off downloads.

        Returns
        -------
        YtDlpResult
            Final process output, snapshots, changed MP3 files, and attempt
            count from the client.
        """
        target_work_dir = work_dir or (
            self.intermediate_dir / FALLBACK_SINGLE_DOWNLOAD_FOLDER
        )
        target_work_dir.mkdir(parents=True, exist_ok=True)

        # The client owns command construction, time limits, file snapshots,
        # and the complete alternate-cookie retry order.
        return self.ytdlp_client.download(url, target_work_dir)

    def _find_recoverable_existing_audio(
        self,
        video_url: str,
        before_snapshot: AudioSnapshot,
        after_snapshot: AudioSnapshot,
    ) -> list[Path]:
        """Find an existing MP3 that can be stamped after a zero-delta success.

        If a prior run created the MP3 but failed while stamping metadata,
        ``yt-dlp`` can later report success without changing the file. With no
        reliable filename in stdout across all extractors, the conservative
        recovery case is exactly one MP3 in the output directory. For YouTube
        that MP3 must also carry this video's ``[id]`` from the output template,
        so a file left behind by a different video is never published as this
        one.
        """
        if before_snapshot.files != after_snapshot.files:
            return []

        existing_audio_files = sorted(after_snapshot.files)
        if len(existing_audio_files) != 1:
            return []

        youtube_video_id = parse_qs(urlparse(video_url).query).get("v", [""])[0]
        if is_youtube_url(video_url) and youtube_video_id:
            if f"[{youtube_video_id}]" not in existing_audio_files[0].name:
                return []

        return existing_audio_files

    def _download_video(
        self,
        video_url: str,
        index: int,
        total: int,
        use_archive: bool,
        final_output_dir: Path | None = None,
    ) -> tuple[str, bool | None]:
        """Download one concrete URL and update queue/archive state.

        Returns ``True`` for success, ``False`` for failure, and ``None`` when
        a premiere or livestream that is not finished should wait for a later
        run without being counted or reported as a failure.
        """
        normalized_url = normalize_youtube_url(video_url)
        target_final_output_dir = final_output_dir or (
            self.downloads_dir / FALLBACK_SINGLE_DOWNLOAD_FOLDER
        )
        target_work_dir = self._work_dir_for_final_output_dir(target_final_output_dir)

        if use_archive:
            # A separate claim lock serializes expanded downloads without
            # holding the archive file lock while yt-dlp runs. Archive readers
            # in the web UI therefore remain responsive.
            with self.archive_store.locked_download_claim():
                if normalized_url in self.archive_store.load():
                    self.logger.info("Already downloaded: %s", normalized_url)
                    return normalized_url, True

                result_url, success = self._download_video_unlocked(
                    normalized_url,
                    index,
                    total,
                    target_final_output_dir,
                    target_work_dir,
                    use_archive=True,
                )
                if success:
                    self.archive_store.append(normalized_url)
                return result_url, success

        # Direct items share the singles scratch folder. Serialize them across
        # CLI processes so snapshots, metadata stamping, and cleanup cannot
        # consume another process's files.
        direct_download_lock = self.intermediate_dir / ".direct-download.lock"
        with locked_text_file(direct_download_lock, "a+", fcntl.LOCK_EX):
            return self._download_video_unlocked(
                normalized_url,
                index,
                total,
                target_final_output_dir,
                target_work_dir,
                use_archive=False,
            )

    def _download_video_unlocked(
        self,
        video_url: str,
        index: int,
        total: int,
        final_output_dir: Path,
        work_dir: Path,
        *,
        use_archive: bool,
    ) -> tuple[str, bool | None]:
        """Run the external download after history checks are settled.

        A ``None`` result is a neutral deferral: the page exists, but the
        stream is live now, scheduled, or still being processed, so no full
        recording exists yet. The URL is not archived, so a later run tries it
        again. ``use_archive`` tells a channel
        or playlist video from a direct queue entry, which decides how a video
        is dropped after repeated failures.
        """
        self.logger.info("[%s/%s] Downloading: %s", index, total, video_url)

        if is_youtube_short_url(video_url):
            self.logger.info("Skipping YouTube Short: %s", video_url)
            self.queue_store.remove_url(video_url)
            self.bypass_store.remove(video_url)
            self._record_activity(f"Skipped Short: {video_url}")
            return video_url, True

        try:
            execution = self._run_ytdlp(video_url, work_dir)
        except subprocess.TimeoutExpired as timeout_error:
            self.logger.error(
                "Timeout after %ss downloading: %s",
                self.download_timeout_seconds,
                video_url,
            )
            # A killed process still carries whatever it managed to write, and
            # that partial output usually says where it stalled.
            partial_output = _partial_output_from_timeout(timeout_error)
            if partial_output:
                self.logger.error("yt-dlp partial output:\n%s", partial_output)
            self._record_failure(
                video_url,
                f"timeout after {self.download_timeout_seconds}s",
            )
            self._finalize_intermediate_cleanup(work_dir)
            return video_url, False
        except Exception as exc:
            self.logger.exception("Error downloading %s", video_url)
            self._record_failure(video_url, f"{type(exc).__name__}: {exc}")
            self._finalize_intermediate_cleanup(work_dir)
            return video_url, False

        # Checked before the exit status: the live-status filter skips a
        # stream with exit status 0 and no file.
        if execution.is_unfinished_stream():
            self.logger.info(
                "Stream not finished (live, scheduled, or still processing); "
                "leaving it for a later run: %s",
                video_url,
            )
            self._record_activity(f"{STREAM_NOT_FINISHED_EVENT_PREFIX}{video_url}")
            self._finalize_intermediate_cleanup(work_dir)
            return video_url, None

        if execution.final.returncode != 0:
            self.logger.error("Failed: %s", video_url)
            self.logger.error("yt-dlp report:\n%s", execution.diagnostic_report())
            reason = execution.activity_reason()
            if execution.failure_blames_the_video():
                reason = self._count_failed_attempt(video_url, use_archive, reason)
            self._record_failure(video_url, reason)
            self._finalize_intermediate_cleanup(work_dir)
            return video_url, False

        audio_files_to_stamp = execution.changed_audio_files
        if not audio_files_to_stamp:
            audio_files_to_stamp = self._find_recoverable_existing_audio(
                video_url,
                execution.before_snapshot,
                execution.after_snapshot,
            )

        if not audio_files_to_stamp:
            # yt-dlp reporting success without producing audio means a
            # postprocessor gave up after the media transfer. The exit status
            # says nothing, so the whole report is the only evidence.
            self.logger.error("No MP3 file changed for successful run: %s", video_url)
            self.logger.error("yt-dlp report:\n%s", execution.diagnostic_report())
            self._record_failure(video_url, "yt-dlp produced no MP3")
            self._finalize_intermediate_cleanup(work_dir)
            return video_url, False

        try:
            self._stamp_audio_files_with_download_time(
                audio_files_to_stamp,
                video_url,
            )
        except Exception as exc:
            self.logger.exception("Metadata stamping failed for %s", video_url)
            self._record_failure(video_url, f"metadata stamping: {exc}")
            self._finalize_intermediate_cleanup(
                work_dir,
                preserve_mp3_files=audio_files_to_stamp,
            )
            return video_url, False

        try:
            published_audio_files = self._publish_audio_files_to_output_dir(
                audio_files_to_stamp,
                final_output_dir,
            )
        except Exception as exc:
            self.logger.exception("Could not publish MP3 for %s", video_url)
            self._record_failure(video_url, f"publishing MP3: {exc}")
            self._finalize_intermediate_cleanup(work_dir)
            return video_url, False

        self._finalize_intermediate_cleanup(work_dir)

        self.queue_store.remove_url(video_url)
        self.bypass_store.remove(video_url)
        self.failed_download_store.clear(video_url)

        downloaded_name = published_audio_files[-1].name
        self.logger.info("Downloaded: %s", downloaded_name)
        self._record_activity(f"Downloaded: {downloaded_name}")
        return video_url, True

    def _count_failed_attempt(
        self, video_url: str, use_archive: bool, reason: str
    ) -> str:
        """Count one failure that blames the video, and drop it at the limit.

        A direct URL leaves the queue and its count is forgotten, so adding it
        again later gets a fresh set of attempts. A channel or playlist video
        keeps its count, because the next listing would offer it again; the
        count is what makes ``_download_targets`` skip it.

        Returns
        -------
        str
            The failure reason with the attempt number or the drop in front,
            so the activity feed and the alert say what happens next.
        """
        attempts = self.failed_download_store.record_failure(video_url)
        if attempts < self.max_download_attempts:
            return f"attempt {attempts} of {self.max_download_attempts}: {reason}"

        if use_archive:
            self.logger.warning(
                "Dropped after %s failed attempts; later runs skip it: %s",
                attempts,
                video_url,
            )
            return f"dropped after {attempts} failed attempts: {reason}"

        self.queue_store.remove_url(video_url)
        self.bypass_store.remove(video_url)
        self.failed_download_store.clear(video_url)
        self.logger.warning(
            "Removed from the queue after %s failed attempts: %s",
            attempts,
            video_url,
        )
        return f"removed from the queue after {attempts} failed attempts: {reason}"

    def _youtube_video_is_too_new(
        self,
        url: str,
    ) -> bool:
        """Return whether a direct YouTube URL should wait for age gating."""
        normalized_url = normalize_youtube_url(url)
        # Consuming before the attempt makes this a genuine one-use override:
        # a failed download does not silently retain permission for later runs.
        if self.bypass_store.consume(normalized_url):
            return False

        metadata = get_video_metadata(
            url,
            self.logger,
            self.cookies_file,
            self.always_use_cookies,
        )
        if metadata is None:
            self.logger.info("Allowed video with unknown age: %s", url)
            return False

        timestamp_raw, upload_date = metadata
        age_check = is_old_enough(
            timestamp_raw,
            upload_date,
            self.min_channel_video_age_hours,
        )
        # Unknown or satisfied age checks proceed; only a known-too-new video waits.
        if age_check is None:
            self.logger.info("Allowed video with unknown age: %s", url)
            return False
        if age_check:
            return False

        self.logger.info(
            "Skipping too-new YouTube video until it is at least %s hours old: %s",
            self.min_channel_video_age_hours,
            url,
        )
        self._record_activity(f"Waiting for age gate: {url}")
        return True

    def _expand_queue_url(self, url: str) -> list[DownloadTarget]:
        """Turn one queue entry into individual download targets."""
        output_dir = self._download_output_dir_for_source(url)
        if is_rumble_channel_url(url):
            return [
                DownloadTarget(
                    video_url=video_url, output_dir=output_dir, use_archive=True
                )
                for video_url in expand_rumble_channel(
                    url, self.channel_count, self.logger
                )
            ]
        if is_channel_or_playlist(url):
            video_urls = expand_channel_or_playlist(
                url,
                self.channel_count,
                self.min_channel_video_age_hours,
                self.logger,
                self.cookies_file,
                self.always_use_cookies,
            )
            return [
                DownloadTarget(
                    video_url=video_url, output_dir=output_dir, use_archive=True
                )
                for video_url in video_urls
            ]

        return [
            DownloadTarget(
                video_url=normalize_youtube_url(url),
                output_dir=output_dir,
                use_archive=False,
            )
        ]

    def _download_targets(
        self, download_targets: list[DownloadTarget]
    ) -> tuple[int, int]:
        """Download targets in order and count the outcomes.

        Archived items are skipped before any work, and ``delay_seconds`` is
        paused only between real download attempts, so a channel whose recent
        videos are all archived costs neither a lock round trip per item nor a
        sleep. ``_download_video`` still re-checks the archive under its claim
        lock, which stays the authority when two processes overlap.

        Parameters
        ----------
        download_targets:
            Concrete videos in the order they should be attempted.

        Returns
        -------
        tuple[int, int]
            ``(successful, failed)``. Archived items count as successful;
            deferred unfinished streams and dropped videos count as neither.
        """
        uses_archive = any(target.use_archive for target in download_targets)
        archived_urls = self.archive_store.load() if uses_archive else set()
        # Channel and playlist videos that failed too often stay listed by
        # YouTube; their saved count is the only thing that stops a retry.
        dropped_urls = (
            {
                video_url
                for video_url, attempts in self.failed_download_store.load().items()
                if attempts >= self.max_download_attempts
            }
            if uses_archive
            else set()
        )
        total = len(download_targets)
        successful = 0
        failed = 0
        attempted_any_download = False
        for index, target in enumerate(download_targets, 1):
            if (
                target.use_archive
                and normalize_youtube_url(target.video_url) in archived_urls
            ):
                self.logger.info("Already downloaded: %s", target.video_url)
                successful += 1
                continue
            if (
                target.use_archive
                and normalize_youtube_url(target.video_url) in dropped_urls
            ):
                self.logger.info(
                    "Skipping a video dropped after repeated failures: %s",
                    target.video_url,
                )
                continue

            # Pace consecutive yt-dlp runs; nothing to pace before the first.
            if attempted_any_download and self.delay_seconds > 0:
                time.sleep(self.delay_seconds)
            attempted_any_download = True

            _, success = self._download_video(
                target.video_url,
                index=index,
                total=total,
                use_archive=target.use_archive,
                final_output_dir=target.output_dir,
            )
            if success is True:
                successful += 1
            elif success is False:
                failed += 1

        return successful, failed

    def download_all(self) -> tuple[int, int]:
        """Process each valid queue entry once.

        Returns
        -------
        tuple[int, int]
            ``(successful, failed)`` counts for concrete videos attempted or
            skipped as completed.
        """
        urls = self.queue_store.read_urls()
        # Both ends of a run are recorded so the activity page can show where
        # one run's work starts and stops. Without a start line, a run that
        # downloads nothing leaves no trace at all.
        source_word = "source" if len(urls) == 1 else "sources"
        self._record_activity(f"Run started: {len(urls)} {source_word} in the queue")
        # Paused channels download nothing, but their old episodes still
        # expire, so pausing a source never leaves stale files in the library.
        retention_dirs = self._retention_channel_output_dirs(
            urls + self.queue_store.load_paused_urls()
        )
        if not urls:
            self.logger.info("No URLs to process.")
            self._run_retention_cleanup(retention_dirs)
            self._record_activity("Run finished: 0 successful, 0 failed")
            return 0, 0

        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.intermediate_dir.mkdir(parents=True, exist_ok=True)
        # Free space from expired channel files before new downloads arrive.
        self._run_retention_cleanup(retention_dirs)

        download_targets: list[DownloadTarget] = []
        # A source that has to be listed first (a channel or a playlist) is the
        # one that can fail without anything failing: yt-dlp returns no entries,
        # so no download is ever attempted. Counting them here is what lets the
        # end of this method tell a blocked run from a quiet week.
        listing_source_count = 0
        listing_sources_without_videos = 0

        for url in urls:
            expanded_targets = self._expand_queue_url(url)
            if is_channel_or_playlist(url):
                listing_source_count += 1
                if not expanded_targets:
                    listing_sources_without_videos += 1
                    self._record_activity(f"No videos listed: {url}")
            for target in expanded_targets:
                if (
                    not target.use_archive
                    and is_youtube_url(target.video_url)
                    and self._youtube_video_is_too_new(target.video_url)
                ):
                    continue
                download_targets.append(target)

        total = len(download_targets)
        successful, failed = self._download_targets(download_targets)

        self._record_activity(f"Run finished: {successful} successful, {failed} failed")
        self._notify_if_run_needs_attention(
            RunFacts(
                listing_source_count=listing_source_count,
                listing_sources_without_videos=listing_sources_without_videos,
                videos_attempted=total,
                downloads_failed=failed,
            )
        )
        return successful, failed

    def download_full_playlist_now(self, playlist_url: str) -> tuple[int, int]:
        """Expand and download every video in one YouTube playlist now.

        Returns
        -------
        tuple[int, int]
            ``(successful, failed)`` counts matching ``download_all()``.
        """
        normalized_url = normalize_youtube_url(playlist_url.strip())
        if not is_youtube_playlist(normalized_url):
            self.logger.info(
                "Full-playlist immediate downloads require a playlist URL: %s",
                normalized_url,
            )
            return 0, 1

        self._record_activity(f"Playlist run started: {normalized_url}")
        current_queue_urls = self.queue_store.read_urls()
        retention_dirs = self._retention_channel_output_dirs(current_queue_urls)
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.intermediate_dir.mkdir(parents=True, exist_ok=True)
        output_dir = self._download_output_dir_for_source(normalized_url)
        video_urls = expand_channel_or_playlist(
            normalized_url,
            self.channel_count,
            self.min_channel_video_age_hours,
            self.logger,
            self.cookies_file,
            self.always_use_cookies,
            full_playlist=True,
        )
        if not video_urls:
            self._record_activity("Playlist run finished: 0 successful, 0 failed")
            self._run_retention_cleanup(retention_dirs)
            return 0, 0

        successful, failed = self._download_targets(
            [
                DownloadTarget(
                    video_url=video_url, output_dir=output_dir, use_archive=True
                )
                for video_url in video_urls
            ]
        )

        self._record_activity(
            f"Playlist run finished: {successful} successful, {failed} failed"
        )
        self._run_retention_cleanup(retention_dirs)
        return successful, failed

    def download_queue_source_now(self, source_url: str) -> tuple[int, int]:
        """Process exactly one saved source using per-source Run now rules.

        Direct videos run without the minimum-age check. Channels use their
        normal expansion filter. Playlist entries receive the same age check
        individually because normal playlist expansion preserves playlist
        order but does not filter by upload age.

        Parameters
        ----------
        source_url:
            Direct video, YouTube channel, or YouTube playlist URL selected on
            the queue page.

        Returns
        -------
        tuple[int, int]
            ``(successful, failed)`` counts for concrete videos attempted.
        """
        normalized_url = normalize_youtube_url(source_url.strip())
        if not is_supported_media_url(normalized_url):
            self.logger.info("Targeted source run requires a media URL: %s", source_url)
            return 0, 1

        self._record_activity(f"Source run started: {normalized_url}")
        current_queue_urls = self.queue_store.read_urls()
        retention_dirs = self._retention_channel_output_dirs(current_queue_urls)
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.intermediate_dir.mkdir(parents=True, exist_ok=True)

        download_targets = self._expand_queue_url(normalized_url)
        if is_youtube_playlist(normalized_url):
            # Playlist expansion keeps source order. Apply the video-age gate
            # here so this manual run cannot pull a just-published episode.
            # Archived entries skip the gate: each check is a metadata request,
            # and _download_targets skips them anyway.
            archived_urls = self.archive_store.load()
            download_targets = [
                target
                for target in download_targets
                if normalize_youtube_url(target.video_url) in archived_urls
                or not self._youtube_video_is_too_new(target.video_url)
            ]

        successful, failed = self._download_targets(download_targets)

        self._record_activity(
            f"Source run finished: {successful} successful, {failed} failed"
        )
        self._run_retention_cleanup(retention_dirs)
        return successful, failed

    def download_single_queue_url(self, url: str) -> tuple[int, int]:
        """Process exactly one direct media URL from the queue.

        Returns
        -------
        tuple[int, int]
            ``(successful, failed)`` counts matching ``download_all()``.
        """
        normalized_url = normalize_youtube_url(url.strip())
        if is_channel_or_playlist(normalized_url):
            self.logger.info(
                "Single-URL immediate downloads require a video URL: %s",
                normalized_url,
            )
            return 0, 1

        if is_youtube_url(normalized_url) and self._youtube_video_is_too_new(
            normalized_url
        ):
            return 0, 0

        current_queue_urls = self.queue_store.read_urls()
        retention_dirs = self._retention_channel_output_dirs(current_queue_urls)
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.intermediate_dir.mkdir(parents=True, exist_ok=True)
        output_dir = self._download_output_dir_for_source(normalized_url)
        _, success = self._download_video(
            normalized_url,
            index=1,
            total=1,
            use_archive=False,
            final_output_dir=output_dir,
        )
        self._run_retention_cleanup(retention_dirs)
        if success is True:
            return 1, 0
        if success is False:
            return 0, 1
        return 0, 0

    def show_stats(self, successful: int, failed: int) -> None:
        """Log a short run summary."""
        self.logger.info("")
        self.logger.info("=" * 40)
        self.logger.info("Download Summary")
        self.logger.info("=" * 40)
        self.logger.info("Successful: %s", successful)
        self.logger.info("Failed: %s", failed)
        self.logger.info("Downloads saved to: %s", self.downloads_dir)
