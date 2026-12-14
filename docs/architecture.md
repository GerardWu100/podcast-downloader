---
title: Architecture
sidebar_position: 2
---

# Architecture

## Component boundaries

```mermaid
flowchart LR
    API["src/podcast_downloader/api.py"] --> Web["src/podcast_downloader/web/"]
    Extension["extension/ (Chrome and Firefox)"] -->|"name and password"| Web
    CLI["src/podcast_downloader/cli.py"] --> Downloads["src/podcast_downloader/downloads/"]
    CLI --> Media["src/podcast_downloader/media/"]
    Web --> Media
    Web --> State["src/podcast_downloader/state/"]
    Web --> Schedule["src/podcast_downloader/schedule.py"]
    Downloads --> Report["src/podcast_downloader/run_report.py"]
    Start --> Report
    Start["start.py"] --> Schedule
    Start --> State
    Downloads --> Media
    Downloads --> State
    Downloads --> Notify["src/podcast_downloader/notifications/"]
    Web --> Notify
```

Each area has one job:

- `src/podcast_downloader/media/` interprets URLs without changing saved state.
- `src/podcast_downloader/state/` owns file formats and locks.
- `src/podcast_downloader/downloads/` turns URLs into MP3 files and runs `yt-dlp`.
- `src/podcast_downloader/notifications/` sends failures to Apprise.
- `src/podcast_downloader/web/` builds the app and owns security, routes, and HTML.
- `src/podcast_downloader/schedule.py` turns the two schedule settings into run times. `start.py`
  sleeps on them and the queue page displays them, so both agree on when the
  next run is.
- `src/podcast_downloader/run_report.py` decides whether a finished run is worth a notification.
  It is pure: the service collects the facts, the notifier sends whatever comes
  back, and an ordinary run produces nothing to send.
- `src/podcast_downloader/api.py` exports the production app created by `create_app()`.

The web app has two clients, both using the same `.env` accounts. A browser
submits a form with a session cookie and form token. The browser extension and
other programs call `/api` with the username and password in an
`Authorization` header. They cannot use the browser cookie: it is `HttpOnly`
and `SameSite=lax`, so scripts cannot read it and the browser does not send it
with a cross-site `POST`. `src/podcast_downloader/web/account_auth.py` owns the account check and
failed-login ban, so both clients follow the same rules.

Both clients add URLs through `src/podcast_downloader/web/queue_actions.py`. Validation,
normalization, duplicate handling, and immediate downloads therefore behave the
same way from the form and the API.

## End-to-end flow

1. Read each non-comment URL from `urls.txt`.
2. Normalize direct YouTube video URLs to canonical watch URLs.
3. Expand YouTube channels and playlists with `yt-dlp --flat-playlist`.
   Channels use `/videos` for normal uploads, `/streams` for livestreams,
   and `/videos` for a bare channel URL. Rumble channels (`/c/name`,
   `/user/name`) use `/videos` or `/livestreams` the same way, read from the
   JSON list inside the tab page (`media/rumble.py`), because yt-dlp's
   Rumble channel extractor drops the tab. Both feeds of one channel resolve
   to the same folder. Scheduled playlist checks consider
   only the newest `channel_count` entries.
4. Wait for direct YouTube videos when
   `min_channel_video_age_hours > 0`, unless the user skips the wait.
5. For channel results, skip Shorts and videos that are too new when the upload
   age is known.
   A row-level playlist run applies the same age test to its recent entries.
   A row-level direct-video run deliberately skips this test.
   Channel results also skip streams whose `live_status` is `is_live`,
   `is_upcoming`, or `post_live`, so they do not take a `channel_count` place.
6. Download the selected items as audio. Use SponsorBlock only for YouTube.
   Every download carries a `--match-filters` rule that skips the same three
   live statuses (`media/live_status.py`). yt-dlp then exits 0 with "does not
   pass filter" and no file; the downloader treats that, a YouTube "premieres
   in" or "will begin" error, and a Rumble embed page that says live as "not
   finished": no failure, no archive entry, and a later run tries again.
7. For exact Rumble hosts, use Chrome request impersonation through
   `curl-cffi` so Cloudflare accepts the requests. If a Rumble download fails,
   read the video record from the embed page and download from it with
   `--load-info-json` (`downloads/rumble_fallback.py`).
8. Follow `always_use_cookies` for YouTube: try with cookies first or without
   them first, then try the other option after a failure, timeout, empty result,
   or placeholder-only metadata.
9. Write MP3 files under the configured output directory. Channels and playlists
   get their own folders; direct videos go into `singles/`.
10. Count a download as successful only when an MP3 is created or changed in the
    active source folder.
11. Add the local completion time and source URL to the MP3 metadata.
12. During a scheduled full-queue pass, delete old channel MP3 files when their
    metadata proves both the download date and source video URL. Playlist and
    single-video files are not removed by retention cleanup.
13. Write detailed diagnostics to `download.log` and short browser messages to
    `activity.log`.
14. Remove successful direct URLs from `urls.txt`. Add successful expanded
    URLs to `downloaded_urls.txt` so later channel scans skip them.

## Why success depends on file changes

A successful process exit is not enough: `yt-dlp` can return `0` without
creating an MP3. The downloader therefore compares the MP3 files in the active
source folder before and after each attempt.

Let:

- $B$ be the set of MP3 files before the attempt.
- $A$ be the set after the attempt.
- $s(p)$ is the state of file $p$, represented by its modification time and size.

A file changed when:

$$
p \notin B
$$

or:

$$
s_A(p) \ne s_B(p)
$$

The attempt succeeds only if at least one file changed. Looking only in the
active folder prevents another process's file from creating a false success.

The downloader passes `--no-mtime`, so source timestamps do not become file
timestamps. After a successful download, an `ffmpeg` copy pass preserves the
audio and writes the local completion time to the `date` tag and source URL to
the `comment` tag. YouTube URLs are normalized first. The tagged copy then
replaces the original with an atomic rename, so the path stays the same but the
inode changes.

Retention uses the embedded local completion date, not the release date or file
modification time. It applies only to current YouTube and Rumble channel folders. Files
without a readable date or source URL stay in place because they cannot be
identified safely.

When a channel MP3 is deleted, its video URL stays in `downloaded_urls.txt`.
Channel expansion returns a channel's newest videos however old they are, so
removing the entry would download a quiet channel's latest episode again every
retention period.

## YouTube cookies

A cookie file carries authentication state. When one exists,
`always_use_cookies` chooses the attempt order:

- `true` (default): use cookies first for downloads, channel/playlist
  expansion, and metadata; retry without them when needed.
- `false`: try without cookies first; retry with cookies when needed.

Non-YouTube downloads never use cookies.

The file uses Netscape/Mozilla text format. Its first line must be
`# HTTP Cookie File` or `# Netscape HTTP Cookie File`; Linux and macOS files
should use LF line endings. The web UI validates the header, converts line
endings to LF, and replaces the file with owner-only permissions.

`src/podcast_downloader/cookie_file.py` reads the same file for display only. Each line's fifth
field is a Unix expiry timestamp, so the settings page can report the earliest
expiry among the YouTube sign-in cookies. A zero there is a session cookie and
has no date to report. That expiry is an upper bound on how long the file
works: YouTube can end a sign-in before its cookies expire.

## Download layout

`output_dir` contains finished MP3s. `intermediate_dir` holds temporary work.
Neither path contains or mirrors the queue files.

```text
downloads/
├── channel-one/channel-one - episode-title [video-id].mp3
├── channel-two/channel-two - episode-title [video-id].mp3
├── playlist-name/creator - episode-title [video-id].mp3
└── singles/creator - episode-title [media-id].mp3
```

Channel folder names come from the source URL after filesystem-safe cleanup.
Playlist names prefer the title from `yt-dlp`; otherwise they use the
`list=` identifier. The media ID keeps episodes with the same title distinct.

## Queue and saved state

The command line and web UI can both change `urls.txt`. The downloader may
remove completed URLs while the web UI appends new ones, so the stores use
interprocess locks to stop one process from overwriting another process's newer
changes.

YouTube `/live/VIDEO_ID` and `/watch?v=VIDEO_ID` URLs become the same watch
URL before queue and bypass comparisons. `downloaded_urls.txt` uses the same
locking so the web UI never reads a partial archive.

The state stores own these rules:

- `QueueStore`: reads, appends, removes, pauses, and resumes `urls.txt`
  entries. A paused entry is a `# paused: <URL>` comment line.
- `ArchiveStore`: reads and writes `downloaded_urls.txt` and owns the download claim lock.
- `BypassStore`: owns one-use age-check exceptions.
- `ActivityLogStore`: appends to and reads the tail of `activity.log`.
- `NotificationStore`: reads and replaces `notifications.json`.

Both logs use the `America/Toronto` timezone and omit seconds for easier
scanning in the browser. Channel and playlist downloads hold a separate claim
lock through duplicate checking, downloading, and success recording. Failed
attempts are not archived. Direct downloads use another process lock because
they share the `singles` scratch folder.

## Deployment modes

### Local command line

- Run `uv run python main.py`.
- Read `config.toml` from the project root.
- Write to `downloads/` by default.
- Group files under direct child folders of the output directory.

### Docker scheduled mode

- `start.py` keeps FastAPI in the main process.
- A background thread runs the scheduler.
- The scheduler launches `python -m podcast_downloader.cli` for the full queue at a fixed time
  of day: `scheduled_run_hour` on every `scheduled_run_interval_days`-th
  calendar day, 06:00 every other day by default. The time comes from the
  calendar, so a restart cannot move it.
- If nothing ran at the last scheduled time, the scheduler catches up once when
  it starts, then follows the fixed schedule again.
- Each full queue pass is bracketed by a write to `run_state.json`, which is
  what the queue page reads for "Last run", what the Run button checks before
  starting a second pass, and what `GET /api/health` answers from.
- A run that stops before downloading anything, and a scheduled run that never
  happened, are reported by the scheduler rather than the downloader: they are
  the two failures the downloader is not running to notice.
- Direct videos added through the web UI start an immediate single-URL run.
- The Run button on the queue page starts an immediate whole-queue run.
- Channels and playlists otherwise wait for the scheduled full-queue run.
- Runtime state lives in `PODCAST_DATA_DIR`.

## Safety boundaries

- `yt-dlp` and SponsorBlock are external dependencies.
- SponsorBlock is used only for YouTube. Other sites use `--no-playlist`.
- Exact Rumble host matching prevents a lookalike host from receiving Rumble settings.
- Queue URLs are passed to `yt-dlp` after `--`, so they cannot become command-line flags.
- Proxy headers are trusted only when `trust_x_forwarded_for = true`.
- Browser sessions are stored in `.ui_sessions.json` and are not tied to the login IP. The IP is used only for temporary login bans.
