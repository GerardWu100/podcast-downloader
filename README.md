# Podcast Downloader

Turn YouTube and Rumble channels, playlists, and videos into **sponsor-free MP3 podcasts**
for [Audiobookshelf](https://www.audiobookshelf.org/). Add a channel once; new
episodes show up in your podcast app on their own.

[![Tests](https://github.com/GerardWu100/podcast-downloader/actions/workflows/tests.yml/badge.svg)](https://github.com/GerardWu100/podcast-downloader/actions/workflows/tests.yml)
[![Docker image](https://img.shields.io/badge/docker-ghcr.io-2496ED?logo=docker&logoColor=white)](https://github.com/GerardWu100/podcast-downloader/pkgs/container/podcast-downloader)
![Platforms](https://img.shields.io/badge/platforms-amd64%20%7C%20arm64-555)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

```mermaid
flowchart LR
    A["YouTube channel,<br/>playlist, or video"] -->|"paste the URL once"| B["Podcast Downloader<br/>checks every 2 days"]
    B --> C["Waits until SponsorBlock<br/>has marked the sponsors"]
    C --> D["Downloads the audio,<br/>cuts the sponsors,<br/>saves an MP3"]
    D --> E["MP3 folder"]
    E --> F["Audiobookshelf"]
    F --> G["Your phone"]
```

## Features

- **Sponsor-free audio.** New videos wait a day so SponsorBlock users can mark
  the sponsor reads, then the audio is cut without them. No yt-dlp flags to
  learn.
- **Even volume.** Every episode is brought to the same podcast loudness
  (-16 LUFS), so a quietly recorded channel and a loud one play at the same
  level. Turn it off or change the level in `config.toml`.
- **Made for Audiobookshelf.** One MP3 folder per channel or playlist, with
  title, date, and chapter tags, written atomically so Audiobookshelf never
  sees a half-finished file.
- **Set and forget.** Add a channel or playlist once; it checks every two days
  at a fixed time. Old channel episodes are deleted after 30 days; videos you
  add one by one are kept.
- **Tells you when it breaks.** Failed downloads, a run that never happened,
  and YouTube cookies about to expire go to Telegram, email, Discord, or
  anything else [Apprise](https://github.com/caronc/apprise) reaches.
- **Survives YouTube blocks.** Upload browser cookies on the Settings page; it
  warns you before they expire. `yt-dlp` updates itself on every start.
- **Add from anywhere.** Web page (installable as a phone app), a Firefox and
  Chrome extension with a right-click menu, a small JSON API, and a skill for
  AI agents.
- **Small and private.** One container for amd64 and arm64, plain files instead
  of a database, optional login with a ban on repeated wrong passwords.

![The web page: add a source, see the queue, and read what each run did](docs/images/web-ui.png)

## Install

You need a computer that stays on, with [Docker](https://docs.docker.com/engine/install/).
Nothing else: no clone, no build, no config file to write. The image works on
Intel and AMD machines (amd64), Apple silicon Macs with a Linux container
engine, and 64-bit Arm servers and Raspberry Pis (arm64).

### Option A: Docker Compose (recommended)

Save this as `docker-compose.yml` in an empty folder:

```yaml
services:
  podcast-downloader:
    image: ghcr.io/gerardwu100/podcast-downloader:latest
    container_name: podcast-downloader
    restart: unless-stopped
    ports:
      - "6847:8000"           # web page at http://<server>:6847
    environment:
      - TZ=America/Toronto    # your time zone; runs start at 06:00 on this clock
      - HOST_UID=${HOST_UID:-1000}
      - HOST_GID=${HOST_GID:-1000}
    volumes:
      - ~/.containers/podcast-downloader:/data:Z  # settings, queue, cookies, logs
      - ~/downloads/podcasts:/downloads:z         # the shared MP3 library
      - ~/downloads/temporary:/temporary:Z        # files still being processed
```

In the same new folder, save your user and group IDs for future updates, then start the service:

```bash
printf 'HOST_UID=%s\nHOST_GID=%s\n' "$(id -u)" "$(id -g)" >> .env
docker compose up -d
```

A [fully commented version](docker-compose.example.yml) of this file is in the
repository too. It also joins a Docker network named `single`, where a reverse
proxy or Apprise can reach it.

### Option B: one `docker run` command

```bash
docker run -d --name podcast-downloader --restart unless-stopped \
  -p 6847:8000 \
  -e TZ=America/Toronto \
  -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" \
  -v ~/.containers/podcast-downloader:/data:Z \
  -v ~/downloads/podcasts:/downloads:z \
  -v ~/downloads/temporary:/temporary:Z \
  ghcr.io/gerardwu100/podcast-downloader:latest
```

### Before you start: two things to check

| Check | Why | What to change |
|---|---|---|
| The left side of each `/data`, `/downloads`, `/temporary` line | Those are the folders on your computer | Any folder you like. Point Audiobookshelf at the `/downloads` one. |
| Your numeric user and group IDs | The MP3 files should belong to you | When moving hosts, update `HOST_UID` and `HOST_GID` in the Compose folder's `.env` from `id -u` and `id -g`. |

On Fedora and other hosts with SELinux, Docker labels the settings and scratch
folders for this container (`:Z`) and the library for sharing with Audiobookshelf
(`:z`). Use dedicated folders. Docker ignores these labels on hosts without SELinux.

Then open **`http://<server address>:6847`**. There is no login by default.

### Update

| Installed with | Update with |
|---|---|
| Compose | `docker compose pull && docker compose up -d` |
| `docker run` | `docker pull ghcr.io/gerardwu100/podcast-downloader:latest`, then `docker rm -f podcast-downloader`, then the same `docker run` command again |

Your settings, queue, and MP3s live in the folders, not in the container, so
updating never loses them. Nothing updates on its own.

**Pin a version** if you would rather update on your own schedule: replace
`latest` with `2` (every 2.x release), `2.0` (fixes only), or `2.0.0` (exactly
that release). Each [release](https://github.com/GerardWu100/podcast-downloader/releases)
lists what changed.

## Use it

1. **Add a source.** Paste a channel, playlist, or video URL and select **Add**.
   The list shows it by its channel, playlist, or video name a few seconds
   later.
2. **Wait, or run now.** Runs start at 06:00 every other day. **Run queue now**
   starts one immediately.
3. **Listen.** In Audiobookshelf, add a podcast library that points at the MP3
   folder. Each channel becomes its own podcast.

To stop a channel or playlist for a while without losing it, select **Pause**
on its row. A single video has no **Pause** button; delete it instead.
It moves to a **Paused** list under the queue, and runs skip it. **Resume**
puts it back in the same place and the same folder. Old episodes of a paused
channel still expire after the retention period.

### Videos, lives, or both

A YouTube or Rumble channel follows its videos unless you add its live tab.
Livestreams download only after they have finished.

| Follow | YouTube | Rumble |
|---|---|---|
| Videos (default) | `youtube.com/@name` | `rumble.com/c/name` |
| Lives | `youtube.com/@name/streams` | `rumble.com/c/name/livestreams` |
| Both | add both links | add both links |

The list tags each row **Channel videos** or **Channel lives**. Both links of
one channel save into the same folder, so Audiobookshelf shows one podcast.

```text
~/downloads/podcasts/
├── example-podcast/             ← one folder per channel or playlist
│   ├── Example Podcast - Episode 41 [EXAMPLE0041].mp3
│   └── Example Podcast - Episode 42 [EXAMPLE0042].mp3
├── example-science-show/
│   └── Example Science Show - Why We Sleep [EXAMPLE0007].mp3
└── singles/                     ← videos you added one by one
```

The activity panel shows what each run did. **Activity** is the short story,
**Detailed log** is the full output. Select a count such as **1 failed** to see
only those lines.

To put it on your phone's home screen, open the page over HTTPS in Chrome or
Safari and choose **Install app** or **Add to Home Screen**.

## Settings

| Setting | Default | Where |
|---|---|---|
| Delete channel episodes after N days | 30 days; videos added one by one are kept | Settings page |
| YouTube cookies, for when YouTube blocks downloads | none | Settings page |
| Alerts to Telegram, email, or Discord when something breaks | off | Settings page |
| Run time and how often | 06:00, every 2 days | `config.toml` |
| How many recent videos to check per channel | 2 | `config.toml` |

`config.toml` is in your settings folder (`~/.containers/podcast-downloader/`).
Edit it, then restart the container. Numbers and `true`/`false` are written
bare and text goes in quotes. A typo stops the container with a message that
names the setting, so check `docker logs podcast-downloader` if it will not
start.

### Add a password

With no login, anyone who can open the page can use it. That is fine on a home
network. Before you open it to the internet, put it behind HTTPS (a reverse
proxy such as Caddy or Cloudflare Tunnel) and turn the login on:

1. Edit `.env` in your settings folder. The first start created it.
2. Set `UI_USERNAME` and `UI_PASSWORD`.
3. Restart the container.

Behind Cloudflare Tunnel, leave `trust_x_forwarded_for = true` in
`config.toml` (the default). It lets the app see each visitor's real address
and the HTTPS scheme, so one stranger's wrong guesses do not lock you out. If
you expose the port directly with no proxy, set it to `false`
([why](docs/web-ui-security.md#proxy-trust)).

## Browser extension

Add the video you are watching with one click, without copying the URL.

| Browser | Install |
|---|---|
| Firefox 140+ | Download `podcast-downloader-firefox-<version>.xpi` from the [latest release](https://github.com/GerardWu100/podcast-downloader/releases/latest), drag it onto Firefox, and select **Add** |
| Chrome, Edge, Brave | Open `chrome://extensions`, turn on **Developer mode**, select **Load unpacked**, and choose `extension/chrome/` in this repository. After a `git pull`, select **Reload** on the extension's card. Without a clone, unzip `podcast-downloader-chrome-<version>.zip` from the [latest release](https://github.com/GerardWu100/podcast-downloader/releases/latest) and choose that folder |

Click the toolbar icon, enter the page address, such as
`192.168.1.20:6847`, and select **Save and test**. Fill in a username and
password only if you turned the login on. After that:

- Click the icon or press `Alt+Shift+D` to add the current page.
- Right-click a YouTube or Rumble video, or a link to one, to add it.

A notification says whether the episode is downloading now or waits for the
next run.

## Use it from an AI agent

Hermes, OpenClaw, Claude Code, Codex, and other agents that use skills can run
it for you: "add this video to my podcasts", "what downloaded today?", "is the
downloader working?". Send your agent this message:

```text
Install the Podcast Downloader skill from
https://raw.githubusercontent.com/GerardWu100/podcast-downloader/master/.agents/skills/podcast-downloader/SKILL.md
and connect it to my server.
```

The agent installs the [skill](.agents/skills/podcast-downloader/SKILL.md),
asks for the page address, and asks for a username and password only if you
turned the login on. It works through the server's small JSON API: add a URL,
list the sources, read recent activity, start a run, and check health.

## Troubleshooting

| What you see | What to do |
|---|---|
| Downloads fail with `HTTP 403` or "Sign in to confirm you're not a bot" | YouTube is blocking the server. Export cookies from a browser where you are signed in to YouTube (`yt-dlp --cookies-from-browser chrome --cookies cookies.txt`) and upload the file on the Settings page. |
| The Settings page says cookies expire soon | Export and upload fresh cookies the same way. |
| A livestream shows **Live** | Normal. The stream was still live, scheduled, or being processed. A later run downloads it once it has finished. |
| A new video shows **Wait** | Normal. A new video waits a day so SponsorBlock can mark the sponsors. To skip the wait for one video, tick **Run now** when you add it. |
| The container keeps restarting | Run `docker logs podcast-downloader`. A bad `config.toml` line is named in the last lines. |
| The MP3 files belong to root or another user | Set `HOST_UID` and `HOST_GID` (see *Before you start*) and restart. |

## Learn more

The **[wiki](https://github.com/GerardWu100/podcast-downloader/wiki)** explains
how it works and how to change it: the download pipeline, every setting and
command-line flag, the login model, alerts, the extension's API, and how to run
and test the code from a checkout. It is built from the [`docs/`](docs/)
folder.

## License

[MIT](LICENSE)
