"""Tell finished livestreams from streams that are not finished yet.

yt-dlp gives every YouTube and Rumble video a ``live_status`` field:

- ``is_upcoming``: scheduled, not started.
- ``is_live``: streaming now. A download would record in real time and keep
  only the part after the download started.
- ``post_live``: just ended; the site is still building the full recording,
  so a download can be cut short.
- ``was_live``: a finished livestream with a full recording.
- ``not_live``: an ordinary upload.

Only the first three wait for a later run. Everything else, including a
missing value, downloads as usual.
"""

from __future__ import annotations

UNFINISHED_LIVE_STATUSES = frozenset({"is_upcoming", "is_live", "post_live"})

# yt-dlp ``--match-filters`` expression that rejects the statuses above.
# ``!=?`` lets a video without a ``live_status`` value through.
# yt-dlp then prints "<title> does not pass filter (...), skipping .." to
# standard output and exits 0 without a file.
UNFINISHED_STREAM_MATCH_FILTER = " & ".join(
    f"live_status!=?{status}" for status in sorted(UNFINISHED_LIVE_STATUSES)
)
YTDLP_FILTER_REJECTION_MARKER = "does not pass filter"


def is_unfinished_live_status(live_status: str) -> bool:
    """Return whether a yt-dlp ``live_status`` value means "wait for later"."""
    return live_status.strip() in UNFINISHED_LIVE_STATUSES
