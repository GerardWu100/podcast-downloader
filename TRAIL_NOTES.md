# Trail notes

## Decisions

- 2026-11-21: All server code is one package, `podcast_downloader`, in `src/podcast_downloader/` (was a package named `src` with generic subpackages such as `state` and `web`). `pyproject.toml` uses the `uv_build` backend, so `uv sync` installs it in editable mode; the Dockerfile installs it after `COPY src` with `--inexact`, because a plain `uv sync` removes the unlocked yt-dlp. `README.md` is copied into the image as package metadata. Data paths, state file names, env vars and the container name did not change.
- 2026-10-11: Declined hang recovery (a watchdog or Docker `HEALTHCHECK`), a PO-token helper container, and Watchtower auto-updates. Docker's restart policy ignores health status anyway; updates stay a manual `docker compose pull`.
- 2026-10-11: Declined a `trusted_proxy` mode setting. The strict `config.toml` loader stops at startup on an unknown key, so renaming or removing any setting breaks every existing deployment.
- 2026-10-11: Settings moved from `config.ini` to `config.toml` because the INI loader silently fell back to defaults on typos. Notification settings stay in `notifications.json`: a web form rewriting the commented `config.toml` would erase its comments.
- 2026-10-11: The agent skill is one curl-based `SKILL.md`, because Hermes installs a skill from its `SKILL.md` URL alone. Do not split it or add a helper script.
- 2026-10-11: Removed a README comparison table with similar tools. Pinchflat matches the main features, so the table invited "just use Pinchflat".
- 2026-10-10: Removed the generated `CODE_EXPLAINED.html`; it went stale after every code change. Do not regenerate it.
- 2026-09-27: A source folder name is saved only after a successful lookup, never the ID fallback. A blocked lookup used to publish into a `UC...`/`PL...` folder and split the podcast in Audiobookshelf.
- 2026-09-01: The last-run record covers only whole-queue passes; single-URL and single-playlist runs are deliberately left out.
- 2026-08-28: The extension sends only the URL, never `skip_age_check`: that flag makes a one-use age bypass and forces a full-playlist run, which are server decisions.
- 2026-08-26: The API and extension reuse the web account in an `Authorization: Basic` header (the session cookie is `HttpOnly` and `SameSite=lax`). No CSRF token, CORS headers or `WWW-Authenticate`; extension settings use `storage.local`, not `sync`, so the password is not copied to other profiles.
- 2026-12-12: Rumble channels needed their own listing, so cross-site source rules live in `media/sources.py` (kind, videos-or-lives feed, display name), Rumble listing in `media/rumble.py`, and both sites share `filter_channel_entries`. Still no provider class: two sites do not need one.
- 2026-12-12: A channel's feed comes from its URL tab (videos by default; `/streams` or `/livestreams` for lives); "both" is two queue lines sharing one folder. Chosen over a per-source setting because it needs no new state file and the extension already sends the tab URL.

- 2026-12-14: A paused source is a `# paused: <URL>` line in `urls.txt`, not a new state file: the downloader already skips comments, so no run path needs a pause check, and the line keeps its place for resume. Chosen a Pause button and a Paused list over drag-and-drop, which is poor on phones. Retention still covers paused channels; adding a paused URL does not resume it.
- 2026-12-14: Commit to this repo only as GerardWu100. Some machines have another GitHub account as their global git identity, so set a repo-local `user.name`/`user.email` on each fresh clone and check `git config user.email` before the first commit.
- 2026-12-15: Volume normalization is single-pass `loudnorm` passed to yt-dlp's `ExtractAudio` step through `--postprocessor-args`, not a separate two-pass ffmpeg run after download. It needs no extra encode and never touches the MP3 tags that retention depends on; it lands within about 1 LU of the target (tested -45 and -18 LUFS inputs: both came out at -16.0 and -15.9).
- 2026-12-15: Only channels and playlists can be paused (UI hides the button, `set_source_paused` refuses a video). Resume still accepts any paused line, so a video paused by hand can come back.
- 2026-12-15: The queue page keeps its place with a small `sessionStorage` script around the existing post-redirect-get forms, not by turning the forms into `fetch` calls; the forms still work without JavaScript.
- 2026-12-15: Declined making Bitwarden fill the extension's settings page. Browsers block one extension's scripts from another extension's pages, so no change to that page can fix it. The workaround (a server sign-in page read by a content script, plus the `scripting` permission) worked in design but the owner judged it not worth the extra surface; copy and paste from the Bitwarden pop-up instead.

## Assumptions

- 2026-10-31: The default `web_embedded` YouTube player client still returns stream URLs that need no GVS PO token. Check with a live download when `HTTP Error 403` appears after metadata succeeds.
- 2026-10-11: Through Cloudflare Tunnel, the last `X-Forwarded-For` entry equals `CF-Connecting-IP`. Check by logging both headers behind the tunnel.

## Gotchas

- 2026-12-15: ffmpeg's `loudnorm` resamples to 192 kHz internally, so the normalize arguments also pass `-ar 48000`. If a source is already MP3, yt-dlp's `ExtractAudio` skips conversion and the normalize arguments never run.

- 2026-12-12: yt-dlp's Rumble channel extractor keeps only `/c/<name>` and lists the front page, which mixes videos and lives, so `/livestreams` cannot go through yt-dlp. Each tab page embeds its list as `<rum-videos-grid><script type="application/json">{"items": [...]}`, about 24 per page, with `live`, `livestream_status` (2 = live now, 0 = ended), and `is_short`.
- 2026-12-12: yt-dlp's `--match-filters` skip exits 0 with "does not pass filter" on stdout and no file, so it must be checked before the exit status and before the Rumble fallback. A YouTube upcoming stream and a Rumble stream with no formats raise an error before the filter runs; the premiere markers and the embed page's `live` code catch those.
- 2026-10-31: Keep yt-dlp `--output` a bare filename template; with an absolute template yt-dlp ignores `--paths`. Put folders in `--paths home:` and `--paths temp:`.
- 2026-08-23: Rumble's Cloudflare returns 403 to plain requests. It needs `--impersonate chrome`, nightly yt-dlp, and the `curl-cffi` extra.
- 2026-12-09: Even with impersonation, the server got 403 on yt-dlp's `embedJS/u3` JSON request while pages loaded (not reproducible from a home Mac). The embed page holds the same record as `p.f["<id>"]={...}`, a JavaScript literal whose tail (`loaded:v()`) is not JSON, and its `ua` map nests formats under height keys. `downloads/rumble_fallback.py` handles both.
- 2026-09-27: Subtracting two datetimes that share one `ZoneInfo` gives wall-clock time, an hour off across daylight-saving changes. Use timestamps for elapsed time.
- 2026-08-26: The CSP needs `manifest-src 'self'` and `worker-src 'self'`; without them `default-src 'none'` silently blocks phone-app install. The manifest and `/sw.js` must stay public, because browsers fetch the manifest without cookies.
- 2026-08-10: `/logs` must return 401, not redirect, on an expired session, or the log box fills with login-page HTML.
- 2026-09-01: The style and script constants in `src/podcast_downloader/web/templates.py` are plain strings, not f-string parts; do not double their braces.
- 2026-08-08: Hand-edited state files may lack a final newline. Every line-per-entry file must append through the shared locked line file, which repairs it; a per-store fix missed one store.
- 2026-08-27: The Dockerfile copies only named runtime files; `.dockerignore` is the second guard that keeps secrets and generated folders (such as `build/`, `dist/`) out of the build context. Add each new one to it and to `tests/test_docker_build_context.py`: a missing entry is invisible on a clean checkout.
- 2026-10-11: Edit the extension only in `extension/src/`, then run `scripts/build_extensions.py`; `chrome/` and `firefox/` are committed builds.
- 2026-08-27: Extension: in Firefox the host-permission request must be the first thing awaited after the click; `btoa` throws on non-ASCII, so encode credentials as UTF-8 first; a browser silently drops a clashing suggested shortcut.

## Open blockers
