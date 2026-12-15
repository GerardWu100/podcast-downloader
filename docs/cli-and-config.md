---
title: CLI and Config
sidebar_position: 3
---

# Command line and configuration

## Common commands

Run one queue pass:

```bash
uv run python main.py
```

Add URLs without downloading them:

```bash
uv run python main.py --add-url "https://www.youtube.com/watch?v=..."
uv run python main.py --add-url "https://www.youtube.com/@channel"
uv run python main.py --add-url "https://www.youtube.com/@channel/videos"
uv run python main.py --add-url "https://www.youtube.com/@channel/streams"
uv run python main.py --add-url "https://rumble.com/c/channel"
uv run python main.py --add-url "https://rumble.com/c/channel/livestreams"
uv run python main.py --add-url "https://videos.example.com/watch/episode-1"
uv run python main.py --add-url "https://www.youtube.com/watch?v=..." --skip-age-check
```

For channels, `/videos` selects normal uploads, and `/streams` (YouTube) or
`/livestreams` (Rumble) selects livestreams. A bare channel URL uses
`/videos`. Queue both URLs to follow both; they publish into one folder.

Read URLs from standard input and append them to the queue:

```bash
uv run python main.py --add-url-stdin < new_urls.txt
```

Use `--skip-age-check` with either add command to bypass the waiting period for
a direct YouTube video on its next run. Other sites do not use this wait.

The web UI offers the same option. For a direct URL, it starts
`python -m podcast_downloader.cli --download-single-url "<url>"` and handles only that URL.
The checkbox also records a one-use exception for a new YouTube video.

For a playlist, it starts
`python -m podcast_downloader.cli --download-full-playlist "<url>"`. This downloads every
playlist entry immediately; scheduled runs consider only the newest
`channel_count` entries.

Each saved queue row also has **Run now**. It starts
`python -m podcast_downloader.cli --download-source-now "<url>"` for only that source. A direct
video bypasses `min_channel_video_age_hours`. A channel or playlist keeps that
age gate and the `channel_count` limit while checking for eligible videos
immediately.

Override the queue file, output folder, or number of recent channel/playlist
entries:

```bash
uv run python main.py -f custom_urls.txt -o ./custom_downloads -n 3
```

`-n` must be at least `1`. `--download-single-url` accepts only individual
URLs. `--download-full-playlist` requires a dedicated YouTube playlist URL.
`--download-source-now` accepts any supported saved source URL.
An add command exits with an error if it adds no new valid URL.

## `config.toml`

The checked-in file is in the project root. It is [TOML](https://toml.io):
one `name = value` line per setting, with no section header. Whole numbers and
`true`/`false` are bare; text and paths are in quotes, such as
`urls_file = "urls.txt"`.

| Key | Purpose | Default |
|---|---|---|
| `urls_file` | Queue file | `urls.txt` |
| `output_dir` | Finished MP3 library | `downloads` |
| `intermediate_dir` | Temporary work directory | `download_work` |
| `channel_count` | Recent channel or playlist entries to check; at least `1` | `2` |
| `min_channel_video_age_hours` | Minimum YouTube video age when known; at least `0`. Rumble has no SponsorBlock, so it never waits | `24` |
| `delay_seconds` | Pause between downloads; at least `0` | `60` |
| `retention_days` | Days to keep YouTube and Rumble channel MP3s; at least `1`. The settings page edits it | `30` |
| `download_timeout_seconds` | Time limit for one attempt; at least `60` | `3600` |
| `max_download_attempts` | Failed attempts that blame the video before it is dropped; at least `1`. Block and network failures do not count | `2` |
| `scheduled_run_hour` | Local hour an automatic run starts, `0` to `23` | `6` |
| `scheduled_run_interval_days` | Calendar days between automatic runs; at least `1` | `2` |
| `cookie_expiry_warning_days` | Days before the sign-in expires to start warning; `0` turns it off | `14` |
| `log_file` | Detailed log; rotates at 5 MB and keeps three older copies | `download.log` |
| `downloaded_urls_file` | Successfully expanded URLs; also prevents duplicates | `downloaded_urls.txt` |
| `bypass_age_check_file` | One-use YouTube waiting-period exceptions | `bypass_age_check_urls.txt` |
| `cookies_file` | Optional Netscape cookie-jar path. Without the key, a `cookies.txt` beside the data is used if it exists | `cookies.txt` |
| `always_use_cookies` | Try cookies first when `true`, last when `false` | `true` |
| `youtube_player_client` | YouTube player API passed to `yt-dlp`; `""` lets it choose | `web_embedded` |
| `ytdlp_verbose` | Add `-v` to every `yt-dlp` attempt | `false` |
| `normalize_volume` | Bring every new episode to `volume_target_lufs` during the MP3 conversion, so sources play at the same level ([details](#volume-normalization)) | `true` |
| `volume_target_lufs` | Target loudness in LUFS, `-70` to `-5`; closer to `0` is louder | `-16` |
| `trust_x_forwarded_for` | Trust client-IP and HTTPS headers from your reverse proxy. Keep `true` behind Cloudflare Tunnel, or every visitor shares one ban record and the session cookie is not marked `Secure`; set `false` when exposed directly ([details](web-ui-security.md#proxy-trust)) | `true` |

## Environment variables

| Variable | Purpose |
|---|---|
| `PODCAST_DATA_DIR` | Move `config.toml`, queue files, `.env`, credentials, and login state |
| `PODCAST_DOWNLOAD_DIR` | Override the finished MP3 directory |
| `PODCAST_INTERMEDIATE_DIR` | Override the scratch directory; Compose maps `$HOME/downloads/temporary` to `/temporary` |
| `YT_DLP_AUTO_UPDATE` | Enable or disable Docker-time `yt-dlp` upgrades |
| `TZ` | Clock the schedule and the logs use; Compose sets `America/Toronto` |
| `HOST_UID` | Host user for mounted Docker files; default `1000` |
| `HOST_GID` | Host group for mounted Docker files; default `1000` |

The `/api` routes need no setting of their own. They accept the same
`UI_USERNAME` and `UI_PASSWORD` accounts as the web page, and need none when
login is off. `yt-dlp` is not in
`uv.lock`; install its current nightly release, the default YouTube
dependencies, and `curl-cffi` with:

```bash
uv pip install --prerelease allow "yt-dlp[default,curl-cffi]"
```

Docker installs it during image build and container startup. The image includes
Deno for YouTube JavaScript challenges. Nightly is intentional because media
site fixes often arrive there first.

## Rumble requests

Rumble can reject a normal command-line client with
`HTTP Error 403: Forbidden`. For exact `rumble.com` URLs, the downloader
passes `--impersonate chrome`. The `curl-cffi` package makes the request
look like it came from Chrome.

This setting is limited to Rumble. Other non-YouTube sites keep the ordinary
`--no-playlist` command.

Rumble's Cloudflare can still refuse the one JSON request that `yt-dlp`'s
Rumble extractor makes (`[RumbleEmbed] ...: Unable to download JSON metadata:
HTTP Error 403: Forbidden`) while the HTML pages load. After any failed Rumble
download, the downloader reads the embed page `https://rumble.com/embed/<id>/`,
which holds the same video record, and runs `yt-dlp --load-info-json` on it.
It takes the audio-only AAC file, else the HLS playlist. Title, channel, date,
and thumbnail are copied when the record has them; if they are missing, the
episode still downloads, named after its embed ID. The log marks this attempt
as "Rumble embed-page fallback". If the embed page gives no media link, the
original error is the one reported.

## YouTube player client

YouTube exposes streams through several player APIs, called “player clients”
by `yt-dlp`. Most now return URLs that require a GVS PO Token, a
proof-of-origin token created by YouTube's web player. Without one, metadata
may load while audio fails with:

```text
ERROR: unable to download video data: HTTP Error 403: Forbidden
```

`youtube_player_client` selects the client. The default
`web_embedded` currently provides usable URLs without a token. Leaving the
setting blank lets `yt-dlp` choose, which currently triggers the 403 error.

If this route closes, the durable fix is a PO Token provider plugin. See the
[yt-dlp PO Token guide](https://github.com/yt-dlp/yt-dlp/wiki/PO-Token-Guide).

## Volume normalization

Channels publish at very different loudness. With `normalize_volume = true`,
yt-dlp's MP3 conversion runs ffmpeg's `loudnorm` filter (the EBU R128
loudness standard), so every episode lands near `volume_target_lufs`:

```text
--postprocessor-args "ExtractAudio+ffmpeg_o:-af loudnorm=I=-16:LRA=11:TP=-1.5 -ar 48000"
```

- LUFS means Loudness Units relative to Full Scale. -16 LUFS is the common
  podcast level; -14 is louder, -19 quieter.
- The filter runs in the conversion that already happens, so there is no
  extra encoding pass. The SponsorBlock cut and tagging copy the audio after it.
- Peaks are kept below -1.5 dBTP (decibels true peak), and the MP3 is written
  at 48 kHz, YouTube's own audio rate.
- The filter runs in one pass and lands within about 1 LU of the target. It
  changes only new downloads; MP3s already in the library keep their volume.

## Failure logs

Each failure is recorded in two places:

- `download.log` contains the exact command and complete standard output and
  error from every attempt, including cookie retries.
- `activity.log`, shown in the web UI, contains one short line with the cause.

The cause is the final `ERROR:` line from the failed attempt, reduced to one
line and capped at 160 characters. Timeouts, metadata failures, and publishing
failures identify themselves.

Retries always use `-v`, so they record the extractor, player client, and
available PO Token provider. A first-attempt success adds no retry output. Set
`ytdlp_verbose = true` when a successful run produces the wrong result. Verbose
output can show the cookie-file path, but never its values.

## Cookies

When `cookies_file` is unset, the app looks for `cookies.txt` in the active
data directory.

`always_use_cookies` controls the order when a cookie file exists:

- `true` (default): use cookies first for YouTube downloads, expansion, and
  metadata; retry once without them if needed.
- `false`: try without cookies first; retry once with cookies if needed.

The file must use Netscape/Mozilla format. Its first line must be
`# HTTP Cookie File` or `# Netscape HTTP Cookie File`. Use LF line endings
on Linux and macOS, or CRLF on Windows. `HTTP Error 400: Bad Request` from
`--cookies` often means the line endings are wrong.

With Docker Compose, the host file is
`$HOME/.containers/podcast-downloader/cookies.txt`; inside the container it is
`/data/cookies.txt`. A project-root `cookies.txt` seeds that file only when
the mounted data directory has no cookie file. The signed-in web UI can
overwrite the configured path, validate the header, convert line endings to LF,
and set permission mode `600`.

## Validation

- A value of the wrong type fails immediately with a `ConfigError` naming the key: text where a number belongs, a number where `true`/`false` belongs, or `true` written in quotes.
- An unknown key fails too, so a misspelled setting such as `retention_day` cannot leave the default silently in force.
- Invalid TOML, such as a duplicated key or text without quotes, fails with the parser's line number.
- Out-of-range values fail: `channel_count < 1`, `min_channel_video_age_hours < 0`, `delay_seconds < 0`, `retention_days < 1`, and `download_timeout_seconds < 60`.
- A blank configured path fails instead of silently using the data directory.
- An out-of-range `scheduled_run_hour` or `scheduled_run_interval_days` stops
  startup rather than falling back to a guess.
- If `urls.txt` is missing, the project creates a starter file with comments and example URLs.
