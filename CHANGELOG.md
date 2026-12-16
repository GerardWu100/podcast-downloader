# Changelog

One version covers the server, the Docker image, and the browser extension.

## Unreleased

- Every new episode is normalized to the same loudness, so channels recorded
  at different levels play at about the same volume. On by default at
  -16 LUFS, the common podcast level. `normalize_volume = false` in
  `config.toml` turns it off, and `volume_target_lufs` changes the level.
  ffmpeg's `loudnorm` filter runs inside the MP3 conversion yt-dlp already
  does, so there is no extra encoding pass. MP3s already in the library are
  not changed.

- Pause a source without deleting it. **Pause** on a queue row moves the
  source to a **Paused** list under the queue; runs skip it until
  **Resume** puts it back in the same place and folder. In `urls.txt` a
  paused source is the line `# paused: <URL>`. Old episodes of a paused
  channel still expire. Adding a paused URL again reports it as paused
  instead of resuming it. The API adds `POST /api/pause`, `POST /api/resume`,
  a `paused` field in `GET /api/queue`, and the `paused_source` outcome for
  `POST /api/add-url`. Only channels and playlists (including a channel's
  lives tab) can be paused: a single video leaves the queue once it
  downloads, so its row has no **Pause** button and `POST /api/pause`
  answers 400 for it.

- The queue page keeps its scroll position after **Run now**, **Pause**,
  **Resume**, or **Delete**, instead of jumping back to the top. The result
  message shows as a floating notice for a few seconds.

- Rumble channels can be followed like YouTube channels: add
  `rumble.com/c/name` (or `/user/name`). Each run checks the newest
  `channel_count` videos, and retention deletes old episodes the same way.
- Choose per channel whether to follow its videos, its lives, or both, on
  YouTube and Rumble. A plain channel link follows videos (unchanged). The
  live tab, `/streams` on YouTube or `/livestreams` on Rumble, follows lives.
  Add both links to follow both; they publish into one folder, so
  Audiobookshelf shows one podcast. The queue tags each row **Channel videos**
  or **Channel lives**, and `GET /api/queue` adds a `feed` field
  (`videos`, `lives`, or `null`).
- Livestreams on YouTube and Rumble download only after they finish. A run
  that finds a stream live now, scheduled, or still being processed skips it
  and leaves it for a later run, so no episode is a partial recording. The
  activity feed shows such a skip as **Live** (`Stream not finished: <url>`);
  it is not a failure and sends no alert. On a channel's `/streams` tab, those
  streams no longer take one of the `channel_count` places.
- `docker-compose.example.yml` joins the `single` network as `external: true`,
  so Compose no longer warns on every start when another project created it.
  On a new server, create it once with `docker network create single`.
- Rumble: when `yt-dlp`'s Rumble extractor fails, for example with
  `Unable to download JSON metadata: HTTP Error 403: Forbidden`, the
  downloader reads the video from Rumble's embed page and downloads its audio
  file directly. Metadata is kept when the page has it and is optional.
- The server code is one package, `podcast_downloader`, in
  `src/podcast_downloader/`. Local commands change from `python -m src.cli` and
  `uvicorn src.api:app` to `python -m podcast_downloader.cli` and
  `uvicorn podcast_downloader.api:app`; run `uv sync` once after pulling. Data
  folders and settings are unchanged.
- The queue lists sources by channel, playlist, or video name, with a
  Channel / Playlist / Video tag, instead of raw URLs. Playlists and videos
  also say who made them ("by Some Channel"). Names are looked up once in the
  background and kept in `source_names.json`.
- `GET /api/queue` returns `{"url", "name", "author", "kind"}` for each source
  instead of a plain URL list.
- `update.sh` is gone; update with `docker compose pull && docker compose up -d`.
- The list's heading is now just **Sources**.
- **Security:** behind a reverse proxy, the login ban now uses the last
  `X-Forwarded-For` entry, the one the proxy added, instead of the first entry
  or `CF-Connecting-IP`. A visitor could previously send a fake address with
  every wrong password and never be banned.
- Tests run on every push and pull request, and an image is published only
  after they pass.
- The README lists the features and has a new, larger screenshot of the web
  page.
- The docs explain why `trust_x_forwarded_for` must stay `true` behind
  Cloudflare Tunnel.

## 2.0.0 — 2026-10-11

The first release of the server as a ready-made Docker image. Install with one
Compose file or one `docker run` command; no clone, no build, no config file to
write. See the [README](https://github.com/GerardWu100/podcast-downloader#readme).

### ⚠️ Upgrading from a clone-based setup

- **Settings moved from `config.ini` to `config.toml`.** The first start
  creates `config.toml` with the default values and ignores `config.ini`. Copy
  any value you changed into `config.toml` (text values now need quotes), run
  `docker compose restart`, then delete `config.ini`. A typo or wrong type now
  stops the container with a message naming the setting, instead of silently
  using the default.
- **Login is now optional.** If your `.env` sets `UI_USERNAME` and
  `UI_PASSWORD`, nothing changes. A new install has no login.

### Install and update

- Published image `ghcr.io/gerardwu100/podcast-downloader` for amd64 and arm64.
  Pin `:2.0.0`, `:2.0`, or `:2`, or follow `:latest`.
- The image sets its own folder paths, so `docker run` needs only three folder
  mounts, a port, and `TZ`.
- The example Compose file needs no `.env` and creates the shared `single`
  network itself.

### Web page

- Login is optional and off by default. A wrong account in `.env` locks the
  page instead of opening it.
- **Settings → Keep episodes**: choose how many days to keep channel episodes.
  The next run uses it; no restart.
- The activity panel's two dropdowns became **Activity / Detailed log** tabs
  and clickable counts (**4 failed**) that filter the log.

### For agents and scripts

- New agent skill: tell Hermes, OpenClaw, Claude Code, or Codex to install it
  from its URL, and it can add videos, report what downloaded, start runs, and
  check health.
- New API routes: `GET /api/queue`, `GET /api/activity`, `POST /api/run`.
  `GET /api/ping` now reports `version` and `login_required`.

### Browser extension

- Username and password are optional, for servers with login off.
- **Save and test** in one step; it reports the server version and login mode.
- A notification on success says whether the episode downloads now or on the
  next run (can be turned off). The button's tooltip repeats the last result.
- Right-clicking a YouTube player embedded in another site adds that video.
- Requests give up after 15 seconds instead of hanging.
- Clear errors when the address points at another app or a proxy login page,
  when the browser permission was removed, and for rejected requests.
- An address typed without `http://` uses http for home-network servers
  (`192.168.x.x`, `localhost`, `.local`) and https otherwise.
- The settings page shows the keyboard shortcut actually assigned, with a
  button to change it.

### Documentation

- The README is now a user guide with a diagram and screenshot.
- Developer documentation moved to the
  [wiki](https://github.com/GerardWu100/podcast-downloader/wiki).
