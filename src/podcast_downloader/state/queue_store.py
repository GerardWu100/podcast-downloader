"""Store and edit the monitored media URL queue under a file lock."""

from __future__ import annotations

import fcntl
import logging
from pathlib import Path

from .file_locks import locked_line_file, locked_text_file

# A paused source stays in ``urls.txt`` as a comment with this prefix. The
# downloader already skips comment lines, so a paused source is never run, and
# the line keeps its place so resuming puts it back where it was.
PAUSED_PREFIX = "# paused: "


def paused_line_url(stripped_line: str) -> str | None:
    """Return the URL of a paused-source line, or ``None`` for any other line.

    Parameters
    ----------
    stripped_line:
        One queue line without surrounding whitespace.
    """
    marker = PAUSED_PREFIX.strip()
    if not stripped_line.lower().startswith(marker):
        return None
    url = stripped_line[len(marker) :].strip()
    return url or None


class QueueStore:
    """Read and edit the saved ``urls.txt`` queue under file locks.

    Parameters
    ----------
    urls_file:
        Queue file containing one media URL per line. Blank lines and comments
        beginning with ``#`` are preserved where practical.
    logger:
        Logger used for invalid-line warnings and mutation diagnostics.
    """

    def __init__(self, urls_file: Path, logger: logging.Logger) -> None:
        """Create a queue store for one queue file."""
        self.urls_file = urls_file
        self.logger = logger

    def _read_locked_lines(self, lock_type: int) -> list[tuple[int, str]]:
        """Read non-empty queue lines while holding the requested file lock.

        Parameters
        ----------
        lock_type:
            Shared or exclusive ``fcntl`` lock constant.

        Returns
        -------
        list[tuple[int, str]]
            One-based line number and stripped text for every non-empty line.
        """
        lines: list[tuple[int, str]] = []
        with locked_text_file(self.urls_file, "r", lock_type) as file_handle:
            for line_number, line in enumerate(file_handle, 1):
                stripped = line.strip()
                if stripped:
                    lines.append((line_number, stripped))
        return lines

    def create_sample_file(self) -> None:
        """Create a starter queue file when the configured queue is missing."""
        sample_content = """# Podcast URLs
# Add one web video URL per line. Lines starting with # are comments.
#
# Supported formats:
# - YouTube individual videos: https://www.youtube.com/watch?v=VIDEO_ID
# - YouTube short URLs: https://youtu.be/VIDEO_ID
# - YouTube channels: https://www.youtube.com/@username
# - YouTube playlists: https://www.youtube.com/playlist?list=PLAYLIST_ID
# - Non-YouTube direct videos: https://videos.example.com/watch/episode-1
#
# Examples:
# https://www.youtube.com/watch?v=dQw4w9WgXcQ
# https://www.youtube.com/@examplechannel
# https://www.youtube.com/playlist?list=PLrAXtmErZgOeiKm4sgNOknGvNjby9efdf
# https://videos.example.com/watch/episode-1
"""
        # The exclusive lock makes a concurrent append and first-time sample
        # creation observe one another instead of overwriting the winner.
        with locked_text_file(self.urls_file, "a+", fcntl.LOCK_EX) as file_handle:
            file_handle.seek(0, 2)
            if file_handle.tell() > 0:
                return
            file_handle.write(sample_content)
        self.logger.info("Created sample URLs file: %s", self.urls_file)
        self.logger.info("Add media URLs to the file, then run the downloader again.")

    def read_urls(self) -> list[str]:
        """Read valid queue entries and ignore comments and blank lines."""
        from ..media.urls import is_supported_media_url

        if not self.urls_file.exists():
            self.logger.error("URLs file not found: %s", self.urls_file)
            self.create_sample_file()
            return []

        urls: list[str] = []
        for line_num, stripped in self._read_locked_lines(fcntl.LOCK_SH):
            if stripped.startswith("#"):
                continue
            if is_supported_media_url(stripped):
                urls.append(stripped)
            else:
                self.logger.warning("Line %s: Invalid URL: %s", line_num, stripped)

        return urls

    def load_normalized_urls(self) -> list[str]:
        """Return normalized valid queue entries for UI rendering."""
        from ..media.urls import is_supported_media_url
        from ..media.youtube import normalize_youtube_url

        if not self.urls_file.exists():
            return []

        try:
            queue_urls: list[str] = []
            for _line_num, stripped in self._read_locked_lines(fcntl.LOCK_SH):
                if stripped.startswith("#"):
                    continue
                if not is_supported_media_url(stripped):
                    self.logger.warning(
                        "Ignoring invalid queue URL while rendering UI: %s",
                        stripped,
                    )
                    continue
                queue_urls.append(normalize_youtube_url(stripped))
            return queue_urls
        except Exception as exc:  # pragma: no cover - logging error path
            self.logger.warning("Could not read queue URLs: %s", exc)
            return []

    def load_paused_urls(self) -> list[str]:
        """Return normalized paused sources in file order for UI rendering."""
        from ..media.urls import is_supported_media_url
        from ..media.youtube import normalize_youtube_url

        if not self.urls_file.exists():
            return []

        paused_urls: list[str] = []
        for _line_num, stripped in self._read_locked_lines(fcntl.LOCK_SH):
            url = paused_line_url(stripped)
            if url and is_supported_media_url(url):
                paused_urls.append(normalize_youtube_url(url))
        return paused_urls

    def _rewrite_matching_line(
        self, url: str, *, paused: bool, replacement: str | None
    ) -> bool:
        """Replace or drop every queue line for one source in one state.

        Parameters
        ----------
        url:
            Source URL in any accepted spelling; lines are matched after
            normalization.
        paused:
            True to match paused-source lines, false to match active lines.
        replacement:
            Text written in place of each matching line, or ``None`` to delete
            it. Other lines, comments, and blank lines are kept as they are.

        Returns
        -------
        bool
            True when at least one line matched and the file was rewritten.
        """
        from ..media.youtube import normalize_youtube_url

        if not self.urls_file.exists():
            return False

        normalized_target = normalize_youtube_url(url.strip())
        with locked_text_file(self.urls_file, "r+", fcntl.LOCK_EX) as file_handle:
            new_lines: list[str] = []
            matched = False
            for line in file_handle.readlines():
                stripped = line.strip()
                line_url = (
                    paused_line_url(stripped)
                    if paused
                    else (None if stripped.startswith("#") else stripped or None)
                )
                if (
                    line_url is None
                    or normalize_youtube_url(line_url) != normalized_target
                ):
                    new_lines.append(line)
                    continue
                # Only the first match is kept; a repeated line would be a
                # duplicate source.
                if replacement is not None and not matched:
                    new_lines.append(f"{replacement}\n")
                matched = True

            if matched:
                file_handle.seek(0)
                file_handle.writelines(new_lines)
                file_handle.truncate()
            return matched

    def remove_url(self, url: str) -> bool:
        """Remove one source from the queue, whether it is active or paused."""
        try:
            removed_active = self._rewrite_matching_line(
                url, paused=False, replacement=None
            )
            removed_paused = self._rewrite_matching_line(
                url, paused=True, replacement=None
            )
        except Exception as exc:  # pragma: no cover - logging error path
            self.logger.warning("Could not remove monitored URL from queue: %s", exc)
            return False
        if removed_active or removed_paused:
            self.logger.debug("Removed monitored URL from queue: %s", url.strip())
        return removed_active or removed_paused

    def pause_url(self, url: str) -> bool:
        """Turn one active source into a paused line in the same place.

        Returns
        -------
        bool
            True when an active line for the source was found and paused.
        """
        from ..media.youtube import normalize_youtube_url

        normalized = normalize_youtube_url(url.strip())
        return self._rewrite_matching_line(
            url, paused=False, replacement=f"{PAUSED_PREFIX}{normalized}"
        )

    def resume_url(self, url: str) -> bool:
        """Turn one paused source back into an active line in the same place.

        Returns
        -------
        bool
            True when a paused line for the source was found and resumed.
        """
        from ..media.youtube import normalize_youtube_url

        normalized = normalize_youtube_url(url.strip())
        return self._rewrite_matching_line(url, paused=True, replacement=normalized)

    def append_urls(self, urls: list[str]) -> int:
        """Append normalized valid URLs while skipping duplicates.

        Parameters
        ----------
        urls:
            Candidate URLs. Blank values, unsupported URLs, and existing
            normalized entries, active or paused, are skipped.

        Returns
        -------
        int
            Number of new URLs written.
        """
        from ..media.urls import is_supported_media_url
        from ..media.youtube import normalize_youtube_url

        if not urls:
            return 0

        added = 0
        with locked_line_file(self.urls_file, "a+", fcntl.LOCK_EX) as queue_lines:
            existing: set[str] = set()
            for entry in queue_lines.entries():
                entry_url = paused_line_url(entry) if entry.startswith("#") else entry
                if entry_url:
                    existing.add(normalize_youtube_url(entry_url))

            for raw_url in urls:
                url = raw_url.strip()
                if not url:
                    continue
                if not is_supported_media_url(url):
                    self.logger.warning("Skipping invalid URL: %s", url)
                    continue

                normalized = normalize_youtube_url(url)
                if normalized in existing:
                    continue

                queue_lines.append_line(normalized)
                existing.add(normalized)
                added += 1

        return added
