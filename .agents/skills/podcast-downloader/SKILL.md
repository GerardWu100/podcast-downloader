---
name: podcast-downloader
description: Control the user's self-hosted Podcast Downloader, which turns YouTube and Rumble channels, playlists, and videos into sponsor-free MP3 podcasts for Audiobookshelf. Use for adding or managing sources, changing downloader settings, starting downloads, checking new episodes and diagnosing failures.
---

# Podcast Downloader

The user runs Podcast Downloader on their own server. Use the JSON API with
`curl` or the web interface for the requested task.

## Install this skill

If the user asked you to install this skill, save this file as `SKILL.md` in a
folder named `podcast-downloader` in your skills directory, then do **First
use** below.

| Agent | How |
|---|---|
| Hermes | `hermes skills install https://raw.githubusercontent.com/GerardWu100/podcast-downloader/master/.agents/skills/podcast-downloader/SKILL.md` |
| OpenClaw | Save to `~/.openclaw/skills/podcast-downloader/SKILL.md`, then check with `openclaw skills list` |
| Claude Code | Save to `~/.claude/skills/podcast-downloader/SKILL.md` |
| Codex and other agents that read `~/.agents/skills` | Save to `~/.agents/skills/podcast-downloader/SKILL.md` |

## First use: connect to the server

1. Check for an existing setup or an open Podcast Downloader tab. Ask for
   the server address only if it is missing or ambiguous.
2. For a one-time request, use the open page or set `PD_SERVER` for this
   shell. For a requested installation, save the address without a trailing
   slash in `~/.config/podcast-downloader/server`.
3. Use the connection check below. A successful response has `ok: true` and
   `app: "podcast-downloader"`. The `login_required` field tells you whether
   the server checked a login. If authentication is needed, use an existing
   matching configuration or the browser sign-in page. Keep passwords out of
   chat, output and command lines.

## Calling the API

For a one-time address, set `PD_SERVER` to that address and use
`PD=(curl -sS --max-time 15)`. For a saved server, use the setup below
after checking that any saved login belongs to that server.

```bash
PD_SERVER=$(cat ~/.config/podcast-downloader/server)
PD=(curl -sS --max-time 15)
if [ -f ~/.config/podcast-downloader/curl.conf ]; then
  PD+=(-K ~/.config/podcast-downloader/curl.conf)
fi
```

| To | Run |
|---|---|
| Add a video, channel, or playlist | `"${PD[@]}" -H 'Content-Type: application/json' -d '{"url": "URL"}' "$PD_SERVER/api/add-url"` |
| Follow a channel's lives | Add its live tab: `youtube.com/@name/streams` or `rumble.com/c/name/livestreams`. A plain channel link follows videos; add both links to follow both |
| Add and download now (skip the one-day wait, or a whole playlist) | same, with `-d '{"url": "URL", "skip_age_check": true}'` |
| See what happened recently | `"${PD[@]}" "$PD_SERVER/api/activity?lines=50"` |
| List the sources, with their names | `"${PD[@]}" "$PD_SERVER/api/queue"` |
| Run every source now | `"${PD[@]}" -X POST "$PD_SERVER/api/run"` |
| Pause a source (keep it, stop downloading) | `"${PD[@]}" -H 'Content-Type: application/json' -d '{"url": "URL"}' "$PD_SERVER/api/pause"` |
| Resume a paused source | same, to `"$PD_SERVER/api/resume"` |
| Check that it is working | `"${PD[@]}" -i "$PD_SERVER/api/health"` |
| Check the connection and version | `"${PD[@]}" "$PD_SERVER/api/ping"` |

Put the URL into the JSON as is; escape a `"` or `\` inside it if there is one.

## Reading the answers

**`/api/add-url`** returns `outcome`:

| `outcome` | Tell the user |
|---|---|
| `added` with `immediate: true` | Added; a single video starts downloading now |
| `added` with `immediate: false` | Added; it downloads on the next scheduled run (06:00 every other day by default) |
| `duplicate` | Already in the queue |
| `paused_source` | Already in the queue but paused; offer to resume it with `/api/resume` |
| `downloaded` | Already downloaded |
| `invalid` (HTTP 400) | Not a video, channel, or playlist link |

"Added" is not "downloaded". A new YouTube video normally waits about a day,
so SponsorBlock can mark the sponsors, unless `skip_age_check` is true.

**`/api/activity`** returns `{"lines": [...]}`, oldest first, each
`[YYYY-MM-DD HH:MM] Event: detail`:

| Line starts with | Meaning |
|---|---|
| `Run started:` / `Run finished:` | Bracket one run; the finished line counts downloads and failures |
| `Downloaded:` | An MP3 is in the library; the text is the file name |
| `Failed:` | That video did not download; the reason follows the URL |
| `Waiting for age gate:` | Too new; it downloads on a later run |
| `Stream not finished:` | A livestream that is live, scheduled, or still processing; it downloads on a later run once finished |
| `Skipped Short:` | A YouTube Short, skipped on purpose |
| `Needs attention:` | Check the reported cause and the server's current status |
| `Deleted expired MP3:` | Retention removed an old episode |
| `<URL> URL has been paused` / `resumed` / `deleted` | Someone changed a source on the web page or through the API |

To answer "what's new?", list the `Downloaded:` lines since the last time the
user asked, or from today, with show names taken from the file names.

**`/api/health`** answers 200 while runs happen on schedule, and 503 when the
due run is more than a few hours late, which means the downloader has stopped.
A brand-new server also answers 503 until its first run finishes.
**`/api/run`** answers 202 when a run started, and 409 when one is already
running.

**`/api/pause`** and **`/api/resume`** answer 200 when the source changed,
400 when asked to pause a single video (only channels and playlists pause),
and 404 when no active (for pause) or paused (for resume) source has that URL.
Use the `url` that `/api/queue` lists.

**`/api/queue`** returns `{"sources": [{"url", "name", "author", "kind", "feed", "paused"}]}`,
active sources first. `paused: true` means runs skip it until it is resumed.
`kind` is `channel`, `playlist`, or `video`; `feed` is `videos` or `lives` for
a channel and `null` otherwise; `author` is the channel behind a
playlist or video. Refer to sources by `name` ("Example Playlist by Example
Channel"). Both are `null` for a few seconds after a source is added, while
the server looks them up.

## Rules

- A 401 can mean missing or rejected credentials. Check the intended server
  and sign-in state. A 429 after repeated failures means a temporary login
  ban. Respect the timeout and continue with independent diagnostics.
- If an add times out, check `/api/queue` before sending it again.
- Do not start `/api/run` again while one is running, and do not run it on a
  timer. The server keeps its own schedule.
- For repeated 403 or sign-in errors, check the activity log and cookie
  status. A refused request alone does not establish that cookies expired.
- For requested work on sources, settings, cookies or alerts, use the
  server's web interface with a browser or computer use. Verify the result.
  Ask the user only for steps that still need their access or decision.

More detail: https://github.com/GerardWu100/podcast-downloader/wiki
