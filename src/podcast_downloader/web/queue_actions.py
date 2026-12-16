"""Queue mutations shared by the browser form and the token API.

Two clients add URLs to the download queue: the HTML form on the queue page and
the JSON endpoint the companion browser extension calls. Both must behave the
same way -- reject unsupported links, normalize YouTube URLs, refuse anything
already downloaded or already queued, and wake the scheduler only for work that
can start right now. Keeping that decision in one function stops the two paths
from drifting apart.
"""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import NamedTuple

from ..media.sources import is_channel_or_playlist
from ..media.urls import is_supported_media_url
from ..media.youtube import (
    is_youtube_playlist,
    is_youtube_url,
    normalize_youtube_url,
)
from ..state.activity_store import ActivityLogStore
from ..state.archive_store import ArchiveStore
from ..state.bypass_store import BypassStore
from ..state.queue_store import QueueStore
from ..trigger import DownloadTrigger

_logger = logging.getLogger("web.queue_actions")


class AddUrlOutcome(StrEnum):
    """Result of one attempt to add a URL to the queue.

    The values double as the ``?msg=`` keys the queue page reads, so the HTML
    form route can redirect with ``str(outcome)`` unchanged.
    """

    INVALID = "invalid"
    ALREADY_DOWNLOADED = "downloaded"
    DUPLICATE = "duplicate"
    PAUSED = "paused_source"
    ADDED = "added"


class PauseOutcome(StrEnum):
    """Result of one attempt to pause or resume a source.

    The values double as the ``?msg=`` keys the queue page reads.
    """

    PAUSED = "paused"
    RESUMED = "resumed"
    NOT_FOUND = "notfound"
    SINGLE_VIDEO = "pause_single_video"


class AddUrlResult(NamedTuple):
    """What happened to one submitted URL.

    Attributes
    ----------
    outcome:
        Which of the end states the submission reached.
    url:
        Normalized URL as it was written to the queue. Empty when the
        submission was rejected as unsupported.
    scheduler_woken:
        True when the scheduler was asked to start on this URL immediately
        instead of waiting for the next scheduled pass. Channel URLs are never
        immediate; they wait for the run that checks recent channel videos.
    """

    outcome: AddUrlOutcome
    url: str
    scheduler_woken: bool


def add_url_to_queue(
    raw_url: str,
    *,
    skip_age_check: bool,
    queue_store: QueueStore,
    archive_store: ArchiveStore,
    bypass_store: BypassStore,
    download_trigger: DownloadTrigger,
) -> AddUrlResult:
    """Validate one URL, append it to the queue, and wake the scheduler.

    Parameters
    ----------
    raw_url:
        Candidate direct video, YouTube channel, or YouTube playlist URL,
        exactly as the client submitted it. Surrounding whitespace is stripped
        here so callers do not each have to remember.
    skip_age_check:
        True when the client wants the item processed now rather than after the
        configured minimum video age. For a YouTube playlist this requests a
        full-playlist run; for a YouTube video it also writes a one-shot entry
        to the age-bypass file. Channel URLs ignore it.
    queue_store:
        Store that owns ``urls.txt``.
    archive_store:
        Store that owns ``downloaded_urls.txt``, used to skip finished items.
    bypass_store:
        Store that owns ``bypass_age_check_urls.txt``.
    download_trigger:
        Scheduler wake-up interface.

    Returns
    -------
    AddUrlResult
        Outcome, the normalized URL, and whether the scheduler was woken.
    """
    # Reject malformed or non-web URLs before touching any state file.
    cleaned_url = raw_url.strip()
    if not is_supported_media_url(cleaned_url):
        return AddUrlResult(AddUrlOutcome.INVALID, "", False)

    # Normalization collapses the many YouTube URL spellings (youtu.be, extra
    # tracking parameters, /shorts/) onto one canonical form, so the duplicate
    # and archive checks below compare like with like.
    normalized = normalize_youtube_url(cleaned_url)

    if normalized in archive_store.load():
        return AddUrlResult(AddUrlOutcome.ALREADY_DOWNLOADED, normalized, False)

    # A paused source stays paused: adding it again does not resume it, so a
    # click in the browser extension cannot undo a deliberate pause unnoticed.
    if normalized in queue_store.load_paused_urls():
        return AddUrlResult(AddUrlOutcome.PAUSED, normalized, False)

    if not queue_store.append_urls([normalized]):
        return AddUrlResult(AddUrlOutcome.DUPLICATE, normalized, False)

    # Direct-video additions wake the scheduler with the exact new URL, so an
    # immediate run cannot expand channels or reprocess older urls.txt entries.
    # Checked playlist additions wake a full-playlist run instead. Channel URLs
    # ignore the request and stay queued for the scheduled channel_count run.
    is_direct_video = not is_channel_or_playlist(normalized)
    if skip_age_check and is_youtube_playlist(normalized):
        download_trigger.queue_full_playlist_download(normalized)
        return AddUrlResult(AddUrlOutcome.ADDED, normalized, True)

    if is_direct_video:
        # The bypass file only affects YouTube's minimum-age policy. Non-YouTube
        # direct videos are immediate already, so writing them there is noise.
        if skip_age_check and is_youtube_url(normalized):
            bypass_store.add(normalized)
        download_trigger.queue_single_url_download(normalized)
        return AddUrlResult(AddUrlOutcome.ADDED, normalized, True)

    return AddUrlResult(AddUrlOutcome.ADDED, normalized, False)


def set_source_paused(
    raw_url: str,
    *,
    pause: bool,
    queue_store: QueueStore,
    activity_store: ActivityLogStore,
) -> PauseOutcome:
    """Pause or resume one source and record the change in the activity log.

    Only channels and playlists can be paused: they bring new episodes on
    every run. A single video leaves the queue once it downloads, so pausing
    it has no use; delete it instead. Resume accepts any paused line, so a
    video paused by hand in ``urls.txt`` can still come back.

    A paused source keeps its line in ``urls.txt`` and its saved folder name,
    so resuming it later publishes into the same Audiobookshelf podcast.

    Parameters
    ----------
    raw_url:
        Source URL in any accepted spelling.
    pause:
        True to pause an active source, false to resume a paused one.
    queue_store:
        Store that owns ``urls.txt``.
    activity_store:
        Store that owns the activity log shown on the queue page.

    Returns
    -------
    PauseOutcome
        ``PAUSED`` or ``RESUMED`` when the source changed, ``SINGLE_VIDEO``
        when a pause was asked for one video, and ``NOT_FOUND`` when no source
        in the expected state has that URL.
    """
    normalized = normalize_youtube_url(raw_url.strip())
    if pause and not is_channel_or_playlist(normalized):
        return PauseOutcome.SINGLE_VIDEO

    changed = (
        queue_store.pause_url(raw_url) if pause else queue_store.resume_url(raw_url)
    )
    if not changed:
        return PauseOutcome.NOT_FOUND

    outcome = PauseOutcome.PAUSED if pause else PauseOutcome.RESUMED
    try:
        activity_store.write_event(f"{normalized} URL has been {outcome}")
    except OSError as exc:
        # The queue change has already succeeded. A logging problem should not
        # turn that completed action into a misleading error.
        _logger.warning("Could not record %s source in activity log: %s", outcome, exc)
    return outcome
