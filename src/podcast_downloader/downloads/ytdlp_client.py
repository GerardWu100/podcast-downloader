"""Run ``yt-dlp`` audio downloads in one small, testable client."""

from __future__ import annotations

import json
import logging
import shlex
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..config import (
    DEFAULT_DOWNLOAD_TIMEOUT_SECONDS,
    DEFAULT_NORMALIZE_VOLUME,
    DEFAULT_VOLUME_TARGET_LUFS,
)
from ..media.live_status import (
    UNFINISHED_STREAM_MATCH_FILTER,
    YTDLP_FILTER_REJECTION_MARKER,
)
from ..media.urls import is_rumble_url
from ..media.youtube import is_youtube_url
from ..media.rumble import FetchPage, fetch_page_impersonating_chrome
from .rumble_fallback import RumbleStreamNotFinishedError, find_rumble_video

SPONSORBLOCK_CATEGORIES = "sponsor,selfpromo"
DEFAULT_YOUTUBE_PLAYER_CLIENT = "web_embedded"
RUMBLE_IMPERSONATE_TARGET = "chrome"
YTDLP_OUTPUT_FILENAME_TEMPLATE = "%(channel,uploader)s - %(title)s [%(id)s].%(ext)s"
# Volume normalization runs ffmpeg's `loudnorm` filter (EBU R128) inside
# yt-dlp's MP3 conversion, so no extra encode pass is needed. Single-pass
# loudnorm measures as it goes and lands within about 1 LU of the target.
# Loudness range (LRA, in LU) the filter allows before it compresses: 11 is the
# filter's default and leaves normal speech dynamics alone.
LOUDNORM_LOUDNESS_RANGE_LU = 11
# Ceiling for true peaks, in dBTP (decibels relative to full scale, measured
# between samples). -1.5 leaves room so the MP3 encoder cannot clip.
LOUDNORM_TRUE_PEAK_DBTP = -1.5
# loudnorm works at 192 kHz internally; this sets the MP3 sample rate back.
# 48 kHz is YouTube's Opus rate, so most episodes keep their original rate.
NORMALIZED_SAMPLE_RATE_HZ = 48000
# yt-dlp sends these ffmpeg arguments to its audio-extraction step only, as
# output options; SponsorBlock cuts and tagging later copy the stream.
EXTRACT_AUDIO_FFMPEG_OUTPUT_ARGS_KEY = "ExtractAudio+ffmpeg_o"
# Info JSON the Rumble fallback writes into the work folder for one attempt.
RUMBLE_FALLBACK_INFO_FILE_TEMPLATE = ".rumble-fallback-{embed_id}.info.json"
RUMBLE_FALLBACK_LABEL = "Rumble embed-page fallback"
# The browser activity feed is one line per event, so the cause shown there has
# to stay short. The full text always remains in the detailed log.
ACTIVITY_REASON_MAX_CHARS = 160
# yt-dlp prefixes fatal messages with this marker. Picking the last one out of
# stderr gives the actual cause rather than a preceding warning.
YTDLP_ERROR_PREFIX = "ERROR:"
# These are yt-dlp's fatal messages for YouTube media whose public page exists
# but whose audio stream has not been released. yt-dlp raises them before the
# live-status filter runs. Cookies cannot make the stream available, so these
# outcomes wait for a later run instead of retrying immediately.
UNRELEASED_YOUTUBE_ERROR_MARKERS = (
    "premieres in ",
    "premieres at ",
    "premieres on ",
    "premiere will begin",
    "live event will begin",
    "live stream will begin",
    "livestream will begin",
)
# Fatal messages that blame YouTube's defences, the network, or a yt-dlp that
# needs an update, rather than the video itself. Every video fails the same way
# while one of these lasts, so these failures do not count toward dropping a
# video; otherwise one blocked week would empty the queue.
BLOCKED_OR_TRANSIENT_ERROR_MARKERS = (
    "http error 403",
    "http error 429",
    "not a bot",
    "po token",
    "requested format is not available",
    "unable to extract",
    "unable to download webpage",
    "unable to download api page",
    "signature extraction failed",
    "nsig extraction failed",
    "timed out",
    "connection reset",
    "connection refused",
    "network is unreachable",
    "temporary failure in name resolution",
)

RunCommand = Callable[..., subprocess.CompletedProcess[str]]


def shorten_to_one_line(text: str, max_chars: int = ACTIVITY_REASON_MAX_CHARS) -> str:
    """Collapse text to one bounded line suitable for the activity feed."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max_chars - 1].rstrip() + "…"


@dataclass(frozen=True)
class AudioSnapshot:
    """MP3 file state captured around one download attempt.

    Attributes
    ----------
    files:
        Mapping from MP3 path to ``(mtime_ns, size_bytes)``. ``mtime_ns`` is
        the filesystem modification time in nanoseconds.
    """

    files: dict[Path, tuple[int, int]]


@dataclass(frozen=True)
class YtDlpAttempt:
    """One ``yt-dlp`` subprocess run and everything it reported.

    Every attempt is kept, not just the last one. A YouTube download can fail
    twice for two different reasons, and only seeing the second one hides half
    the evidence.

    Attributes
    ----------
    command:
        Exact argument list handed to the subprocess.
    used_cookies:
        Whether this attempt passed ``--cookies``.
    verbose:
        Whether this attempt ran with ``-v``.
    returncode:
        Process exit status.
    stdout:
        Standard output, unmodified.
    stderr:
        Standard error, unmodified. Carries yt-dlp's errors and warnings.
    label:
        Names a special attempt in the log, such as the Rumble fallback.
    """

    command: list[str]
    used_cookies: bool
    verbose: bool
    returncode: int
    stdout: str
    stderr: str
    label: str = ""

    def describe(self, attempt_number: int) -> str:
        """Return this attempt's full diagnostic block for the detailed log."""
        cookie_state = "with cookies" if self.used_cookies else "without cookies"
        verbose_state = ", verbose" if self.verbose else ""
        label_state = f", {self.label}" if self.label else ""
        sections = [
            f"attempt {attempt_number} ({cookie_state}{verbose_state}{label_state}) "
            f"exited {self.returncode}",
            f"  command: {shlex.join(self.command)}",
        ]
        for stream_name, stream_text in (
            ("stderr", self.stderr),
            ("stdout", self.stdout),
        ):
            stripped_text = stream_text.strip()
            if stripped_text:
                indented = "\n".join(
                    f"    {line}" for line in stripped_text.splitlines()
                )
                sections.append(f"  {stream_name}:\n{indented}")
        return "\n".join(sections)

    def error_line(self) -> str:
        """Return the last ``ERROR:`` line, or the last stderr line.

        yt-dlp writes warnings before the fatal message, so the final
        ``ERROR:`` line is the cause worth surfacing.
        """
        stderr_lines = [line.strip() for line in self.stderr.splitlines()]
        error_lines = [
            line for line in stderr_lines if line.startswith(YTDLP_ERROR_PREFIX)
        ]
        if error_lines:
            return error_lines[-1]
        remaining_lines = [line for line in stderr_lines if line]
        if remaining_lines:
            return remaining_lines[-1]
        return f"yt-dlp exited {self.returncode} with no error output"

    def is_unfinished_stream(self) -> bool:
        """Return whether yt-dlp says the stream is not finished yet.

        Two signals count: a YouTube "premieres in" or "will begin" error, and
        the live-status filter skipping a stream that is live now, scheduled,
        or still being processed. The filter writes its message to standard
        output and exits 0.

        Returns
        -------
        bool
            ``True`` only for a recognized not-finished signal. Other
            unavailable-video messages remain failures because they may need
            operator attention.
        """
        normalized_error = self.error_line().casefold()
        if any(
            marker in normalized_error for marker in UNRELEASED_YOUTUBE_ERROR_MARKERS
        ):
            return True
        return YTDLP_FILTER_REJECTION_MARKER in self.stdout

    def blames_the_video(self) -> bool:
        """Return whether the failure looks specific to this video.

        Returns
        -------
        bool
            ``False`` for a recognized block, network, or outdated-extractor
            message, which would fail every video alike. ``True`` otherwise,
            for example "Video unavailable" or "Private video".
        """
        normalized_error = self.error_line().casefold()
        return not any(
            marker in normalized_error for marker in BLOCKED_OR_TRANSIENT_ERROR_MARKERS
        )


@dataclass(frozen=True)
class YtDlpResult:
    """Observable result of a complete audio-download request.

    Attributes
    ----------
    attempts:
        Every subprocess run, in order. Always at least one.
    changed_audio_files:
        MP3 files created or changed across all attempts.
    before_snapshot:
        MP3 state before the first attempt.
    after_snapshot:
        MP3 state after the final attempt.
    rumble_stream_not_finished:
        Whether the Rumble embed page said the stream is live now or not
        started. The fallback then runs no download.
    """

    attempts: list[YtDlpAttempt]
    changed_audio_files: list[Path]
    before_snapshot: AudioSnapshot
    after_snapshot: AudioSnapshot
    rumble_stream_not_finished: bool = False

    @property
    def final(self) -> YtDlpAttempt:
        """Return the attempt whose outcome the caller acts on."""
        return self.attempts[-1]

    def diagnostic_report(self) -> str:
        """Return every attempt's command and output for the detailed log."""
        return "\n".join(
            attempt.describe(attempt_number)
            for attempt_number, attempt in enumerate(self.attempts, start=1)
        )

    def activity_reason(self) -> str:
        """Return one short line naming the cause, for the browser feed."""
        return shorten_to_one_line(self.final.error_line())

    def is_unfinished_stream(self) -> bool:
        """Return whether the stream is live, scheduled, or still processing."""
        return self.rumble_stream_not_finished or self.final.is_unfinished_stream()

    def failure_blames_the_video(self) -> bool:
        """Return whether the final failure counts toward dropping the video."""
        return self.final.blames_the_video()


class YtDlpClient:
    """Construct and execute ``yt-dlp`` audio-download commands.

    Parameters
    ----------
    cookies_file:
        Optional Netscape-format cookie file used only for YouTube.
    always_use_cookies:
        When ``True``, try YouTube with cookies and retry without them. When
        ``False``, try without cookies and retry with them.
    logger:
        Destination for retry messages and per-attempt command lines.
    run_command:
        Subprocess-compatible callable; tests may inject a deterministic fake.
    download_timeout_seconds:
        Wall-clock limit for one ``yt-dlp`` attempt.
    youtube_player_client:
        YouTube player API yt-dlp requests stream URLs from. An empty string
        leaves the choice to yt-dlp. See ``DEFAULT_YOUTUBE_PLAYER_CLIENT``.
    verbose:
        When ``True``, pass ``-v`` on every attempt. The retry attempt is
        always verbose regardless, so this only affects first attempts and
        runs that never retry.
    fetch_page:
        Returns a URL's HTML for the Rumble embed-page fallback. Tests pass a
        fake; the default uses Chrome impersonation through curl-cffi.
    normalize_volume:
        When ``True``, convert every episode to ``volume_target_lufs`` so
        sources play at the same level.
    volume_target_lufs:
        Target integrated loudness in LUFS for ``normalize_volume``.
    """

    def __init__(
        self,
        *,
        cookies_file: Path | None,
        always_use_cookies: bool,
        logger: logging.Logger,
        run_command: RunCommand = subprocess.run,
        download_timeout_seconds: int = DEFAULT_DOWNLOAD_TIMEOUT_SECONDS,
        youtube_player_client: str = DEFAULT_YOUTUBE_PLAYER_CLIENT,
        verbose: bool = False,
        fetch_page: FetchPage = fetch_page_impersonating_chrome,
        normalize_volume: bool = DEFAULT_NORMALIZE_VOLUME,
        volume_target_lufs: float = DEFAULT_VOLUME_TARGET_LUFS,
    ) -> None:
        self.cookies_file = cookies_file
        self.always_use_cookies = always_use_cookies
        self.logger = logger
        self.run_command = run_command
        self.download_timeout_seconds = download_timeout_seconds
        self.youtube_player_client = youtube_player_client.strip()
        self.verbose = verbose
        self.fetch_page = fetch_page
        self.normalize_volume = normalize_volume
        self.volume_target_lufs = volume_target_lufs

    def snapshot_audio(self, work_dir: Path) -> AudioSnapshot:
        """Capture recursive MP3 modification time and size state."""
        captured_files: dict[Path, tuple[int, int]] = {}

        # Include subfolders created by the extractor, but stay inside this
        # source's private work directory.
        for audio_file in work_dir.rglob("*.mp3"):
            if not audio_file.is_file():
                continue
            file_stat = audio_file.stat()
            captured_files[audio_file] = (
                file_stat.st_mtime_ns,
                file_stat.st_size,
            )
        return AudioSnapshot(files=captured_files)

    @staticmethod
    def changed_audio_files(
        before_snapshot: AudioSnapshot,
        after_snapshot: AudioSnapshot,
    ) -> list[Path]:
        """Return MP3 paths created or changed between two snapshots."""
        return sorted(
            audio_file
            for audio_file, after_state in after_snapshot.files.items()
            if before_snapshot.files.get(audio_file) != after_state
        )

    def _audio_options(self, work_dir: Path, *, verbose: bool) -> list[str]:
        """Return the options every audio download shares."""
        # `--paths` only applies to relative output templates; an absolute
        # `--output` makes yt-dlp ignore it and warn. Setting both the final
        # (`home`) and scratch (`temp`) folders here keeps every file inside
        # `work_dir` no matter what the process working directory is.
        command = [
            "yt-dlp",
            "--paths",
            f"home:{work_dir}",
            "--paths",
            f"temp:{work_dir}",
            "--extract-audio",
            "--audio-format",
            "mp3",
            "--audio-quality",
            "0",
            "--no-mtime",
            "--embed-thumbnail",
            # Also embeds the video's chapter markers, which yt-dlp shifts to
            # match the audio left after --sponsorblock-remove.
            "--add-metadata",
            "--output",
            YTDLP_OUTPUT_FILENAME_TEMPLATE,
        ]
        if self.normalize_volume:
            command.extend(["--postprocessor-args", self._loudnorm_args()])
        if verbose:
            # `-v` adds the extractor trail: which player client answered,
            # which formats came back, and whether a PO token provider was
            # available. It prints the cookie file path but never cookie
            # values, so it is safe to keep in the log.
            command.append("-v")
        return command

    def _loudnorm_args(self) -> str:
        """Return the ``--postprocessor-args`` value that normalizes volume.

        Example for the default -16 LUFS target::

            ExtractAudio+ffmpeg_o:-af loudnorm=I=-16:LRA=11:TP=-1.5 -ar 48000
        """
        loudnorm_filter = (
            f"loudnorm=I={self.volume_target_lufs:g}"
            f":LRA={LOUDNORM_LOUDNESS_RANGE_LU:g}"
            f":TP={LOUDNORM_TRUE_PEAK_DBTP:g}"
        )
        return (
            f"{EXTRACT_AUDIO_FFMPEG_OUTPUT_ARGS_KEY}:"
            f"-af {loudnorm_filter} -ar {NORMALIZED_SAMPLE_RATE_HZ}"
        )

    def build_download_command(
        self,
        url: str,
        work_dir: Path,
        cookies_file: Path | None,
        *,
        verbose: bool = False,
    ) -> list[str]:
        """Build one audio-download command with a safe URL separator."""
        command = self._audio_options(work_dir, verbose=verbose)
        # A stream that is live now would be recorded in real time from the
        # moment the download starts; a scheduled or just-ended one has no full
        # recording yet. Skip all three and let a later run fetch the finished
        # recording.
        command.extend(["--match-filters", UNFINISHED_STREAM_MATCH_FILTER])
        if is_youtube_url(url):
            command.extend(["--sponsorblock-remove", SPONSORBLOCK_CATEGORIES])
            # Pinning the player client keeps yt-dlp off the API responses whose
            # stream URLs require a PO token and answer plain requests with
            # HTTP 403 Forbidden.
            if self.youtube_player_client:
                command.extend(
                    [
                        "--extractor-args",
                        f"youtube:player_client={self.youtube_player_client}",
                    ]
                )
        else:
            command.append("--no-playlist")
            if is_rumble_url(url):
                # Rumble's Cloudflare checks reject ordinary HTTP clients. The
                # curl-cffi yt-dlp extra supplies a matching browser transport.
                command.extend(["--impersonate", RUMBLE_IMPERSONATE_TARGET])
        if cookies_file is not None:
            command.extend(["--cookies", str(cookies_file)])

        # `--` keeps a user-supplied URL beginning with `-` from becoming an
        # option to yt-dlp.
        command.extend(["--", url])
        return command

    def build_info_file_command(self, info_file: Path, work_dir: Path) -> list[str]:
        """Build a Rumble fallback command that downloads from an info JSON.

        The attempt is always verbose: it only runs after a failure, and its
        log should show which media URL was taken.
        """
        return [
            *self._audio_options(work_dir, verbose=True),
            "--impersonate",
            RUMBLE_IMPERSONATE_TARGET,
            "--load-info-json",
            str(info_file),
        ]

    def _run_attempt(
        self,
        url: str,
        work_dir: Path,
        cookies_file: Path | None,
        *,
        verbose: bool,
    ) -> YtDlpAttempt:
        """Run one bounded ``yt-dlp`` subprocess attempt and record it."""
        command = self.build_download_command(
            url,
            work_dir,
            cookies_file,
            verbose=verbose,
        )
        return self._run_command(
            command, used_cookies=cookies_file is not None, verbose=verbose
        )

    def _run_command(
        self,
        command: list[str],
        *,
        used_cookies: bool,
        verbose: bool,
        label: str = "",
    ) -> YtDlpAttempt:
        """Run one bounded ``yt-dlp`` command and record what it reported."""
        # Debug level reaches the detailed log file but not the terminal, so
        # the exact flags are always recoverable without console noise.
        self.logger.debug("yt-dlp command: %s", shlex.join(command))
        process = self.run_command(
            command,
            capture_output=True,
            text=True,
            timeout=self.download_timeout_seconds,
            check=False,
        )
        return YtDlpAttempt(
            command=command,
            used_cookies=used_cookies,
            verbose=verbose,
            returncode=process.returncode,
            stdout=process.stdout or "",
            stderr=process.stderr or "",
            label=label,
        )

    def _run_rumble_fallback(self, url: str, work_dir: Path) -> YtDlpAttempt | None:
        """Download a Rumble video from its embed page's video record.

        Returns ``None`` when the embed page gives no media URL; the failed
        extractor attempt then stays the reported outcome, because its error
        says more than "the fallback found nothing".

        Raises
        ------
        RumbleStreamNotFinishedError
            When the embed page says the stream is live now or not started.
        """
        try:
            video = find_rumble_video(url, self.fetch_page)
        except RumbleStreamNotFinishedError:
            raise
        except Exception as exc:  # noqa: BLE001
            # RumbleFallbackError, urllib's OSError, and curl-cffi's own
            # request errors, which this module does not import, all land here.
            self.logger.warning(
                "%s found no media for %s: %s", RUMBLE_FALLBACK_LABEL, url, exc
            )
            return None

        info_file = work_dir / RUMBLE_FALLBACK_INFO_FILE_TEMPLATE.format(
            embed_id=video.embed_id
        )
        info_file.write_text(json.dumps(video.info), encoding="utf-8")
        self.logger.info(
            "%s: downloading %s from %s",
            RUMBLE_FALLBACK_LABEL,
            video.embed_id,
            video.info["formats"][0]["url"],
        )
        try:
            return self._run_command(
                self.build_info_file_command(info_file, work_dir),
                used_cookies=False,
                verbose=True,
                label=RUMBLE_FALLBACK_LABEL,
            )
        finally:
            info_file.unlink(missing_ok=True)

    def _first_attempt_cookies(self, url: str) -> Path | None:
        """Choose cookies for the first attempt according to configured policy."""
        if not is_youtube_url(url) or self.cookies_file is None:
            return None
        return self.cookies_file if self.always_use_cookies else None

    def _retry_cookies(
        self,
        url: str,
        first_attempt_cookies: Path | None,
    ) -> tuple[bool, Path | None]:
        """Return whether to retry and which alternate cookie mode to use.

        Parameters
        ----------
        url:
            Media URL from the failed first attempt.
        first_attempt_cookies:
            Cookie file used by the first attempt, or ``None`` for a plain
            request.

        Returns
        -------
        tuple[bool, Path | None]
            ``(should_retry, cookies_file)``. A true decision with ``None``
            means retry without cookies.
        """
        if not is_youtube_url(url) or self.cookies_file is None:
            return False, None

        # YouTube gets one retry using the other cookie choice.
        if self.always_use_cookies and first_attempt_cookies is not None:
            return True, None
        if not self.always_use_cookies and first_attempt_cookies is None:
            return True, self.cookies_file
        return False, None

    def download(self, url: str, work_dir: Path) -> YtDlpResult:
        """Run an audio download, including one alternate-cookie retry.

        A zero exit status without a changed MP3 is treated as a failed
        attempt for retry purposes. The service may still recover one existing
        MP3 after this client returns when a prior metadata pass failed.

        The retry always runs with ``-v`` so that a download which is actually
        broken leaves a full extractor trail in the log, while runs that
        succeed the first time stay quiet.

        Parameters
        ----------
        url:
            Direct media URL passed to ``yt-dlp``.
        work_dir:
            Source-scoped scratch folder for downloads and snapshots.

        Returns
        -------
        YtDlpResult
            Every attempt's command and output, plus MP3 state around them.
        """
        work_dir.mkdir(parents=True, exist_ok=True)
        before_snapshot = self.snapshot_audio(work_dir)
        first_attempt_cookies = self._first_attempt_cookies(url)
        attempts = [
            self._run_attempt(
                url,
                work_dir,
                first_attempt_cookies,
                verbose=self.verbose,
            )
        ]
        after_snapshot = self.snapshot_audio(work_dir)
        changed_files = self.changed_audio_files(before_snapshot, after_snapshot)

        first_attempt_failed = attempts[0].returncode != 0 or not changed_files
        should_retry, retry_cookies = self._retry_cookies(
            url,
            first_attempt_cookies,
        )
        if (
            first_attempt_failed
            and should_retry
            and not attempts[0].is_unfinished_stream()
        ):
            if first_attempt_cookies is not None:
                self.logger.info(
                    "Cookie YouTube download failed (%s); "
                    "retrying without cookies, verbosely",
                    attempts[0].error_line(),
                )
            else:
                self.logger.info(
                    "Plain YouTube download failed (%s); "
                    "retrying with cookies file %s, verbosely",
                    attempts[0].error_line(),
                    self.cookies_file,
                )
            attempts.append(
                self._run_attempt(
                    url,
                    work_dir,
                    retry_cookies,
                    verbose=True,
                )
            )
            after_snapshot = self.snapshot_audio(work_dir)
            changed_files = self.changed_audio_files(
                before_snapshot,
                after_snapshot,
            )

        # Rumble's extractor needs one JSON request that Cloudflare sometimes
        # refuses. The embed page holds the same record, so try it before
        # giving up. It runs after any Rumble failure, since an extractor that
        # breaks for another reason is just as well served by it, but not after
        # the live-status filter skipped the stream on purpose.
        rumble_stream_not_finished = False
        if (
            (attempts[-1].returncode != 0 or not changed_files)
            and is_rumble_url(url)
            and not attempts[-1].is_unfinished_stream()
        ):
            try:
                fallback_attempt = self._run_rumble_fallback(url, work_dir)
            except RumbleStreamNotFinishedError as exc:
                self.logger.info("%s: %s: %s", RUMBLE_FALLBACK_LABEL, exc, url)
                rumble_stream_not_finished = True
                fallback_attempt = None
            if fallback_attempt is not None:
                attempts.append(fallback_attempt)
                after_snapshot = self.snapshot_audio(work_dir)
                changed_files = self.changed_audio_files(
                    before_snapshot,
                    after_snapshot,
                )

        return YtDlpResult(
            attempts=attempts,
            changed_audio_files=changed_files,
            before_snapshot=before_snapshot,
            after_snapshot=after_snapshot,
            rumble_stream_not_finished=rumble_stream_not_finished,
        )
