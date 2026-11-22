---
title: Development
sidebar_position: 8
---

# Development

How to run the code from a checkout, test it, and ship it. For what the parts
do, read [Architecture](architecture.md) first.

## Run from a checkout

You need Python 3.13+, `ffmpeg`, and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/GerardWu100/podcast-downloader.git
cd podcast-downloader
uv sync --dev
uv pip install --prerelease allow "yt-dlp[default,curl-cffi]"
cp .env.example .env    # optional: set UI_USERNAME and UI_PASSWORD for a login
uv run uvicorn podcast_downloader.api:app --host 127.0.0.1 --port 8000
```

`yt-dlp` is not in `uv.lock`. It is installed separately because YouTube fixes
usually appear in its nightly releases first, and the container upgrades it at
every start. `curl-cffi` gets Rumble past its Cloudflare checks.

A local run keeps `config.toml`, the queue, logs, and state in the project
root. Set `PODCAST_DATA_DIR` to keep them somewhere else.

`uvicorn` alone serves the web page but never runs the schedule. `start.py`
runs both, the way the container does:

```bash
uv run python start.py
```

## Command line

Everything the web page does is also a command, so scripts and agents need no
browser session.

| Command | Does |
|---|---|
| `uv run python main.py` | One pass over the queue in `urls.txt` |
| `uv run python main.py -f my_urls.txt -o ./out -n 3` | Same, with another queue file, output folder, and number of recent videos |
| `uv run python main.py --add-url "<url>"` | Add a URL to the queue (`--skip-age-check` to skip the wait once) |
| `uv run python main.py --add-url-stdin < new_urls.txt` | Add many URLs |
| `uv run python main.py --download-single-url "<url>"` | Download one video now |
| `uv run python main.py --download-full-playlist "<url>"` | Download a whole playlist |
| `uv run python main.py --download-source-now "<url>"` | Run one saved source now |

See [CLI and Config](cli-and-config.md) for every flag and setting.

AI agents talking to a deployed server use [the agent skill](https://github.com/GerardWu100/podcast-downloader/blob/master/.agents/skills/podcast-downloader/SKILL.md),
a single `SKILL.md` that calls the JSON API with `curl`. It is one file on
purpose: Hermes installs a skill from the URL of its `SKILL.md` alone. The
agent keeps the server address and any login in `~/.config/podcast-downloader/`,
never in the skill.

## Tests and checks

```bash
uv run python -m pytest -q                         # offline test suite
uv run python scripts/sponsorblock_smoke_check.py  # live SponsorBlock check
```

The suite needs no network. The smoke check calls the real SponsorBlock API,
so it stays outside `tests/`. GitHub Actions runs the suite
(`.github/workflows/tests.yml`) on every push and pull request, and the image
workflow runs it first, so a failing commit is never published.

## Screenshots

The README screenshots come from the app running on sample data, never on a
real queue:

```bash
uv run python scripts/seed_demo_data.py /tmp/podcast-demo
PODCAST_DATA_DIR=/tmp/podcast-demo uv run uvicorn podcast_downloader.api:app --port 8765
```

Then capture `http://127.0.0.1:8765/` in dark mode, 860 px wide at twice the
pixel density, and save it over `docs/images/web-ui.png`. The narrow width
makes the text large where GitHub shrinks the image to the README's width.

## Project layout

All server code is one package, `podcast_downloader`, in `src/podcast_downloader/`.
`uv sync` installs it in editable mode, so code changes take effect without a
reinstall.

| Path | Holds |
|---|---|
| `main.py`, `start.py` | Command-line entry point; container supervisor (web server plus scheduler) |
| `src/podcast_downloader/downloads/` | Download orchestration, `yt-dlp`, MP3 tags |
| `src/podcast_downloader/media/` | URL validation and YouTube rules |
| `src/podcast_downloader/state/` | Queue, archive, activity, login, and last-run files, each behind a lock |
| `src/podcast_downloader/web/` | Web pages, JSON API, login, and browser security |
| `src/podcast_downloader/notifications/` | Apprise alerts |
| `config.toml` | Shipped settings; the container copies it on first start |
| `extension/src/` | Browser extension source; `extension/chrome/` and `extension/firefox/` are the ready-to-load builds made from it. Not part of the server image |
| `docs/` | This documentation; the source of the GitHub wiki |
| `tests/`, `scripts/` | Automated tests; manual checks and packaging tools |

Settled design choices and known traps are in
[`TRAIL_NOTES.md`](../TRAIL_NOTES.md).

## Docker from a checkout

`docker-compose.yml` builds the image from the checkout instead of pulling it.
It needs a `.env` in the repository and the `single` network:

```bash
cp .env.example .env
docker network inspect single >/dev/null 2>&1 || docker network create single
docker compose up --build -d
```

To update it, pull and rebuild:
`git pull && docker compose up --build -d`.

## Releases

One version number covers the server, the Docker image, and the extension. It
is written once, in `pyproject.toml`; `tests/test_version.py` fails when the
extension manifests disagree, and `/api/ping` reports it.

| What | How it ships |
|---|---|
| `latest` image | Each push to `master` that changes the server builds `ghcr.io/gerardwu100/podcast-downloader:latest` and `:sha-<commit>`, for amd64 and arm64. |
| Release image | Pushing tag `vX.Y.Z` builds `:X.Y.Z`, `:X.Y`, and `:X`. |
| Release notes | `CHANGELOG.md`, copied into the GitHub release. |
| Browser extension | The release's Chrome `.zip` and signed Firefox `.xpi`. See [Browser Extension](browser-extension.md). |
| Wiki | `uv run python scripts/publish_wiki.py` copies `docs/` to the GitHub wiki. Edit `docs/`, never the wiki itself; the next publish overwrites it. |

To cut release `X.Y.Z`:

1. Set `version = "X.Y.Z"` in `pyproject.toml` and `"version"` in both
   `extension/src/manifest*.json`, then run the tests.
2. Add a `## X.Y.Z` section at the top of `CHANGELOG.md`.
3. Commit and push, then tag: `git tag vX.Y.Z && git push origin vX.Y.Z`.
4. Build the extension: `uv run python scripts/build_extensions.py --zip --sign`.
   It refreshes `extension/chrome/` and `extension/firefox/` (commit them) and
   writes the release files into `dist/`.
5. Create the release with the notes and both archives:
   `gh release create vX.Y.Z --title "X.Y.Z" --notes-file <notes> dist/*.zip dist/*.xpi`.

Use a major version for a change that needs the user to act, such as a
renamed setting; a minor version for new features; a patch for fixes.
