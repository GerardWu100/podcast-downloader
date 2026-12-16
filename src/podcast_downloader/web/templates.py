"""Render browser-facing HTML pages without mutating application state."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable

from fastapi.responses import HTMLResponse

from ..config import MAXIMUM_RETENTION_DAYS, MINIMUM_RETENTION_DAYS
from ..state.activity_store import NO_ACTIVITY_MESSAGE, NO_DOWNLOAD_LOG_MESSAGE

# Passed to the page as a JSON array so the browser recognises an empty log by
# the exact sentence the store writes, rather than by a pattern that has to be
# kept in step with it by hand.
EMPTY_LOG_MESSAGES_JSON = json.dumps([NO_ACTIVITY_MESSAGE, NO_DOWNLOAD_LOG_MESSAGE])

# Where this project lives. The help page sends people here for the browser
# extension, which is not served by this application: the extension has to be
# downloaded onto the machine you browse with, which is often not the machine
# running the server.
PROJECT_REPOSITORY_URL = "https://github.com/GerardWu100/podcast-downloader"
EXTENSION_RELEASES_URL = f"{PROJECT_REPOSITORY_URL}/releases/latest"
# The agent skill as one file, which Hermes and others install from a URL.
AGENT_SKILL_URL = (
    "https://raw.githubusercontent.com/GerardWu100/podcast-downloader/master/"
    ".agents/skills/podcast-downloader/SKILL.md"
)

# Every page shares this inline SVG favicon. Keeping it as a data URI avoids a
# static-file route and prevents browsers from requesting a missing
# `/favicon.ico`. The SVG stays readable so its artwork can be edited here.
FAVICON_ACCENT_COLOR = "%232563eb"  # "#2563eb", matching --accent in BASE_STYLES
FAVICON_TAG = (
    '<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,'
    "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E"
    f"%3Crect width='32' height='32' rx='7' fill='{FAVICON_ACCENT_COLOR}'/%3E"
    "%3Cpath d='M16 7v10m0 0l-4-4m4 4l4-4' fill='none' stroke='%23fff'"
    " stroke-width='2.4' stroke-linecap='round' stroke-linejoin='round'/%3E"
    "%3Cpath d='M9 22h14' fill='none' stroke='%23fff' stroke-width='2.4'"
    " stroke-linecap='round'/%3E%3C/svg%3E"
    '" />'
)

# Tags that let a phone install the site as an app from its browser menu. The
# manifest carries the app name, colors, and Android icons. iOS ignores the
# manifest icons and uses `apple-touch-icon` instead, so both are listed. The
# `apple-mobile-web-app-*` tags are the older iOS equivalent of the manifest's
# `display: standalone`; Safari has read the manifest since iOS 16.4, but an
# iPhone on anything earlier opens the home-screen icon in a normal Safari tab
# without them. The two theme colors tint the phone's status bar to match the
# page background, which is what makes an installed window stop looking like a
# web page.
HEAD_APP_TAGS = f"""{FAVICON_TAG}
  <link rel="manifest" href="/static/manifest.json" />
  <link rel="apple-touch-icon" href="/static/apple-touch-icon.png" />
  <meta name="apple-mobile-web-app-title" content="Podcasts" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <meta name="theme-color" content="#f0f2f5" media="(prefers-color-scheme: light)" />
  <meta name="theme-color" content="#0d121a" media="(prefers-color-scheme: dark)" />"""

# Registering the service worker is what turns "add a bookmark to the home
# screen" into a real install. The failure is ignored on purpose: the site
# works normally without it, and registration is refused on plain HTTP, so a
# local run over http://127.0.0.1 outside localhost should not log an error.
SERVICE_WORKER_SCRIPT = """
    if ('serviceWorker' in navigator) {
      window.addEventListener('load', () => {
        navigator.serviceWorker.register('/sw.js').catch(() => {});
      });
    }
"""

DARK_PALETTE_TOKENS = """
    color-scheme:dark;
    --bg:#101418; --surface:#171d23; --input-bg:#111820; --input-focus:#0f1720;
    --border:#2a3440; --text:#e5edf5; --muted:#9aa8b6;
    --accent:#60a5fa; --accent-hov:#3b82f6; --accent-soft:#12263d;
    --accent-border:#255783; --ok-bg:#0f2f1d; --ok-text:#86efac;
    --ok-border:#166534; --warn-bg:#30230d; --warn-text:#facc15;
    --warn-border:#854d0e; --danger:#fca5a5; --danger-hov:#fecaca;
    --danger-bg:#2a1215; --danger-border:#7f1d1d;
    --log-bg:#0a0e14; --log-border:#1e293b; --log-hover:rgba(255,255,255,.035);
    --log-text:#e2e8f0; --log-time:#94a3b8; --log-ok:#34d399; --log-warn:#fcd34d;
    --log-err:#fb7185; --log-info:#93c5fd; --log-dim:#64748b; --log-neutral:#cbd5e1;
    --log-ok-soft:rgba(52,211,153,.16); --log-warn-soft:rgba(252,211,77,.16);
    --log-err-soft:rgba(251,113,133,.16); --log-info-soft:rgba(147,197,253,.16);
    --log-dim-soft:rgba(100,116,139,.18); --scrollbar:#334155;
    --log-day-bg:rgba(10,14,20,.94); --log-run-bg:rgba(147,197,253,.08);
    --log-run-edge:rgba(147,197,253,.32); --log-link:#93c5fd; --log-link-hover:#dbeafe;
    --shadow:0 1px 2px rgba(0,0,0,.35),0 10px 24px rgba(0,0,0,.24);
"""

BASE_STYLES = (
    """
  :root {
    color-scheme:light dark;
    --bg:#f0f2f5; --surface:#fff; --input-bg:#f8f9fa; --input-focus:#fff;
    --border:#e1e4e8; --text:#1c1e21; --muted:#6b7280;
    --accent:#2563eb; --accent-hov:#1d4ed8; --accent-soft:#eff6ff;
    --accent-border:#bfdbfe; --ok-bg:#f0fdf4; --ok-text:#166534;
    --ok-border:#bbf7d0; --warn-bg:#fffbeb; --warn-text:#92400e;
    --warn-border:#fde68a; --danger:#b91c1c; --danger-hov:#991b1b;
    --danger-bg:#fef2f2; --danger-border:#fecaca;
    --log-bg:#1a2332; --log-border:#2d3a4d; --log-hover:rgba(255,255,255,.04);
    --log-text:#dbe4f0; --log-time:#8b9cb3; --log-ok:#4ade80; --log-warn:#fbbf24;
    --log-err:#f87171; --log-info:#7dd3fc; --log-dim:#8b9cb3; --log-neutral:#cbd5e1;
    --log-ok-soft:rgba(74,222,128,.14); --log-warn-soft:rgba(251,191,36,.14);
    --log-err-soft:rgba(248,113,113,.14); --log-info-soft:rgba(125,211,252,.14);
    --log-dim-soft:rgba(139,156,179,.12); --scrollbar:#3d4f66;
    --log-day-bg:rgba(26,35,50,.94); --log-run-bg:rgba(125,211,252,.07);
    --log-run-edge:rgba(125,211,252,.30); --log-link:#93c5fd; --log-link-hover:#bfdbfe;
    --shadow:0 1px 3px rgba(0,0,0,.08),0 1px 2px rgba(0,0,0,.06); --r:10px;
  }
  body.theme-dark {
"""
    + DARK_PALETTE_TOKENS
    + """  }
  @media (prefers-color-scheme:dark) {
    body:not(.theme-light) {
"""
    + DARK_PALETTE_TOKENS
    + """    }
  }
  *,*::before,*::after { box-sizing:border-box; margin:0; padding:0; }
  body {
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
    background:var(--bg); color:var(--text); line-height:1.5; font-size:14px;
  }
  .card {
    background:var(--surface); border:1px solid var(--border);
    border-radius:var(--r); padding:22px 24px; box-shadow:var(--shadow);
  }
  .card-label {
    font-size:.7rem; font-weight:700; text-transform:uppercase;
    letter-spacing:.06em; color:var(--muted); margin-bottom:14px; display:block;
  }
  input[type="text"],input[type="password"] {
    width:100%; padding:9px 12px; font-size:.875rem; border:1px solid var(--border);
    border-radius:7px; outline:none; background:var(--input-bg); color:var(--text);
    transition:border-color .15s,box-shadow .15s,background .15s;
  }
  input[type="file"] {
    width:100%; padding:7px 10px; font-size:.82rem; border:1px solid var(--border);
    border-radius:7px; outline:none; background:var(--input-bg); color:var(--text);
  }
  input[type="text"]:focus,input[type="password"]:focus {
    border-color:var(--accent); background:var(--input-focus);
    box-shadow:0 0 0 3px rgba(37,99,235,.12);
  }
  input::placeholder { color:var(--muted); opacity:.72; }
  .btn {
    padding:9px 20px; font-size:.875rem; font-weight:600;
    background:var(--accent); color:#fff; border:none; border-radius:7px;
    cursor:pointer; transition:background .15s; white-space:nowrap;
  }
  .btn:hover { background:var(--accent-hov); }
  .msg-ok   { background:var(--ok-bg); color:var(--ok-text); border:1px solid var(--ok-border); }
  .msg-warn { background:var(--warn-bg); color:var(--warn-text); border:1px solid var(--warn-border); }
  .msg-err  { background:var(--danger-bg); color:var(--danger); border:1px solid var(--danger-border); }
  .msg-ok,.msg-warn,.msg-err {
    border-radius:7px; padding:9px 14px; font-size:.82rem; margin-bottom:12px;
  }
  .bypass-row { margin-top:10px; }
.bypass-row label {
  display:flex; align-items:center; gap:6px; cursor:pointer;
  font-size:.78rem; color:var(--muted); font-weight:normal;
}

/* Keep controls easy to scan and use on small screens. */
:root {
  --bg-accent:#e7eef9; --surface-raised:#fff; --border-strong:#cbd5e1;
  --shadow:0 1px 2px rgba(23,32,51,.05),0 12px 30px rgba(23,32,51,.06);
  --shadow-focus:0 0 0 3px rgba(37,99,235,.16); --r:14px;
}
body.theme-dark {
  --bg:#0d121a; --bg-accent:#151e2b; --surface:#151c25;
  --surface-raised:#19222d; --border:#293543; --border-strong:#39495c;
  --shadow:0 1px 2px rgba(0,0,0,.32),0 16px 34px rgba(0,0,0,.22);
  --shadow-focus:0 0 0 3px rgba(96,165,250,.18);
}
@media (prefers-color-scheme:dark) {
  body:not(.theme-light) {
    --bg:#0d121a; --bg-accent:#151e2b; --surface:#151c25;
    --surface-raised:#19222d; --border:#293543; --border-strong:#39495c;
    --shadow:0 1px 2px rgba(0,0,0,.32),0 16px 34px rgba(0,0,0,.22);
    --shadow-focus:0 0 0 3px rgba(96,165,250,.18);
  }
}
html { min-height:100%; background:var(--bg); }
body {
  min-height:100vh;
  background:
    radial-gradient(circle at 15% -10%, var(--bg-accent), transparent 38rem),
    var(--bg);
}
.card { padding:22px; }
.card-label { letter-spacing:.08em; }
input[type=text],input[type=password] {
  min-height:42px; padding:10px 12px; border-color:var(--border-strong);
  border-radius:9px;
}
input[type=file] {
  min-height:42px; border-color:var(--border-strong); border-radius:9px;
}
input:focus,select:focus,button:focus-visible,a:focus-visible {
  outline:none; border-color:var(--accent); box-shadow:var(--shadow-focus);
}
.btn {
  min-height:42px; border-radius:9px;
  transition:background .15s,transform .15s;
}
.btn:active { transform:translateY(1px); }
.msg-ok,.msg-warn,.msg-err { border-radius:9px; padding:10px 13px; }
.text-link { color:var(--accent); text-decoration:none; font-weight:600; }
.text-link:hover { text-decoration:underline; text-underline-offset:3px; }
"""
)


# Chrome shared by the signed-in pages: the queue and the settings page. These
# are plain strings rather than f-string fragments, so their braces stay single.
APP_LAYOUT_STYLES = """
/* The side margin is fluid rather than a fixed pixel cap on the content.
   Browser zoom scales pixels and rem alike, so a `max-width:900px` column keeps
   the same 900 CSS pixels while the window grows: zooming out shrinks the
   content and leaves ever-wider empty margins. A vw-based gutter grows with the
   window instead, so the page keeps filling it at any zoom level. */
body { padding:38px clamp(0.75rem, 4vw, 3.2rem) 54px; }
.page { width:100%; display:flex; flex-direction:column; gap:18px; }
header {
  display:flex; justify-content:space-between; align-items:center;
  gap:16px; margin-bottom:2px; padding:0 2px;
}
/* The brand may shrink and wrap its description; the controls may not, so
   a long description never squeezes the navigation buttons. */
.brand { min-width:0; }
.header-actions { display:flex; align-items:center; gap:8px; flex-shrink:0; }
.brand h1 { font-size:1.42rem; font-weight:750; letter-spacing:-.025em; }
.brand p  { font-size:.78rem; color:var(--muted); }
/* The title is a link back to the queue at "/". It is styled as plain text so
   the header still reads as a heading, with the colour change on hover as the
   only hint that it can be clicked. */
.brand h1 a { color:inherit; text-decoration:none; }
.brand h1 a:hover { color:var(--accent); }
.brand h1 a:focus-visible { outline:2px solid var(--accent); outline-offset:3px; border-radius:4px; }
.nav-link {
  font-size:.78rem; color:var(--muted); background:var(--surface);
  padding:6px 12px; border:1px solid var(--border); border-radius:6px;
  cursor:pointer; transition:color .15s,border-color .15s;
  text-decoration:none; line-height:1.5;
}
.nav-link:hover { color:var(--text); border-color:var(--accent); }
.theme-toggle {
  font-size:.78rem; color:var(--muted); background:var(--surface);
  padding:6px 12px; border:1px solid var(--border); border-radius:6px;
  cursor:pointer; transition:color .15s,border-color .15s;
}
.theme-toggle:hover { color:var(--text); border-color:var(--accent); }
.logout-btn {
  font-size:.78rem; color:var(--muted); background:var(--surface); text-decoration:none;
  padding:6px 12px; border:1px solid var(--border); border-radius:6px;
  cursor:pointer; transition:color .15s,border-color .15s;
}
.logout-btn:hover { color:#dc2626; border-color:#dc2626; }
.card { transition:border-color .15s,box-shadow .15s; }
.card:hover { border-color:var(--border-strong); }
@media (max-width:640px) {
  /* Only the vertical padding changes here; the side gutter is already fluid. */
  body { padding-top:22px; padding-bottom:36px; }
  .page { gap:14px; }
  header { align-items:flex-start; gap:14px; }
  .header-actions { flex-wrap:wrap; justify-content:flex-end; }
}
@media (max-width:440px) {
  header { flex-direction:column; }
  .header-actions { width:100%; justify-content:flex-start; }
  .card { padding:18px; }
}
"""

# Styles for the settings page forms: the cookie upload and the Apprise card.
SETTINGS_FORM_STYLES = """
.file-row { display:grid; grid-template-columns:minmax(0,1fr) auto; gap:8px; align-items:center; }
.retention-row { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin-bottom:8px; font-size:.85rem; }
.retention-row label { margin:0; font-weight:normal; }
.retention-row input[type=number] {
  width:6em; padding:7px 9px; border:1px solid var(--border);
  border-radius:6px; background:var(--bg); color:var(--text); font-size:.88rem;
}
.retention-row .btn { margin-top:0; width:auto; }
.field { display:flex; flex-direction:column; gap:5px; margin-bottom:14px; }
.field > label { font-size:.78rem; font-weight:600; color:var(--text); }
.field input[type=text],.field input[type=url] {
  width:100%; padding:9px 11px; border:1px solid var(--border);
  border-radius:6px; background:var(--bg); color:var(--text); font-size:.88rem;
}
.field-hint { font-size:.74rem; color:var(--muted); line-height:1.5; }
.field-hint code {
  background:var(--input-bg); border:1px solid var(--border); border-radius:4px;
  padding:1px 5px; font-size:.92em; word-break:break-all;
}
.check-row { display:flex; align-items:center; gap:8px; font-size:.86rem;
  color:var(--text); margin-bottom:16px; }
.form-actions { display:flex; gap:8px; margin-top:4px; }
.form-actions .btn { margin-top:0; width:auto; flex:1; }
/* The base `.btn:hover` rule also matches a secondary button, so the hover
   colour has to be restated here or Test looks identical to Save. */
.btn-secondary,.btn-secondary:hover {
  background:var(--surface); color:var(--text); border:1px solid var(--border);
}
.btn-secondary:hover { border-color:var(--accent); }
.notify-result { margin-top:12px; font-size:.82rem; line-height:1.45; word-break:break-word; }
.notify-result.ok { color:#15803d; }
.notify-result.err { color:#b91c1c; }
.notify-unsaved {
  margin-top:12px; font-size:.82rem; font-weight:600; color:#b45309;
  background:var(--warn-bg, rgba(180,83,9,.1)); border:1px solid rgba(180,83,9,.35);
  border-radius:7px; padding:8px 11px;
}
.settings-intro { font-size:.82rem; color:var(--muted); line-height:1.55; margin-bottom:16px; }
/* What the cookie file in use contains, and when its sign-in runs out. Cookies
   expire quietly, so the answer belongs beside the upload box rather than in a
   log nobody reads until downloads have already started failing. */
.cookie-status {
  margin-bottom:16px; padding:12px 14px; border:1px solid var(--border);
  border-radius:8px; background:var(--input-bg);
}
.cookie-status-label {
  display:block; font-size:.66rem; font-weight:700; letter-spacing:.07em;
  text-transform:uppercase; color:var(--muted); margin-bottom:5px;
}
.cookie-summary { font-size:.82rem; color:var(--text); overflow-wrap:anywhere; }
.cookie-expiry { margin-top:6px; font-size:.82rem; line-height:1.5; }
.cookie-expiry--plain { color:var(--muted); }
.cookie-expiry--warn { color:var(--warn-text); font-weight:600; }
.cookie-expiry--err { color:var(--danger); font-weight:600; }
@media (max-width:640px) {
  .file-row { display:flex; flex-direction:column; }
  .file-row .btn { width:100%; }
  .form-actions { flex-direction:column; }
}
"""

# Theme toggle shared by both signed-in pages. Interpolating this constant into
# an f-string inserts its braces verbatim, so they are not doubled here.
THEME_SCRIPT = """
const savedTheme = localStorage.getItem('podcast-theme');
const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
const themeButton = document.getElementById('theme-toggle');

function applyTheme(theme) {
  document.body.classList.toggle('theme-dark', theme === 'dark');
  document.body.classList.toggle('theme-light', theme === 'light');
  themeButton.textContent = theme === 'dark' ? 'Light' : 'Dark';
}

applyTheme(savedTheme || (prefersDark ? 'dark' : 'light'));
themeButton.addEventListener('click', () => {
  const next = document.body.classList.contains('theme-dark') ? 'light' : 'dark';
  localStorage.setItem('podcast-theme', next);
  applyTheme(next);
});
"""


# Keep the reader's place on the queue page. Every button on it posts a form,
# and the server answers with a redirect to ``/``, which a browser shows from
# the top. The script saves the scroll position just before a form is sent and
# returns to it after the redirect. The status message sits at the top of the
# page, so after a restore it is shown as a floating notice for a few seconds.
# A position older than SCROLL_RESTORE_MAX_AGE_MS is ignored, so a later visit
# opens at the top as usual. Interpolating this constant into an f-string
# inserts its braces verbatim, so they are not doubled here.
QUEUE_SCROLL_SCRIPT = """
const SCROLL_KEY = 'podcast-queue-scroll';
const SCROLL_RESTORE_MAX_AGE_MS = 15000;
const MESSAGE_FLOAT_MS = 5000;

document.querySelectorAll('form[method="post"]').forEach(form => {
  form.addEventListener('submit', () => {
    sessionStorage.setItem(
      SCROLL_KEY, JSON.stringify({ y: window.scrollY, at: Date.now() }));
  });
});

(() => {
  const raw = sessionStorage.getItem(SCROLL_KEY);
  sessionStorage.removeItem(SCROLL_KEY);
  if (!raw) return;
  let saved;
  try { saved = JSON.parse(raw); } catch (_) { return; }
  if (!saved || Date.now() - saved.at > SCROLL_RESTORE_MAX_AGE_MS) return;
  if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
  window.scrollTo(0, saved.y);

  const message = document.querySelector('.card .msg-ok, .card .msg-warn, .card .msg-err');
  if (!message || message.getBoundingClientRect().bottom > 0) return;
  message.classList.add('msg-float');
  setTimeout(() => message.remove(), MESSAGE_FLOAT_MS);
})();
"""

# Floating copy of the status message, used after the scroll position is
# restored. Interpolating this constant into an f-string inserts its braces
# verbatim, so they are not doubled here.
QUEUE_SCROLL_STYLES = """
.msg-float {
  position:fixed; left:50%; bottom:20px; transform:translateX(-50%);
  z-index:20; max-width:min(560px, calc(100vw - 32px));
  box-shadow:0 6px 24px rgba(0,0,0,.18);
}
"""

# Extra styles for the activity panel: day headings, run dividers, and the
# filter row. Interpolating this constant into an f-string inserts its braces
# verbatim, so they are not doubled here.
LOG_PANEL_STYLES = r"""
/* A day heading every time the date changes. Timestamps in the log show only
   the time, so without these a reader cannot tell yesterday from last week. It
   sticks to the top of the scroll box, so the day stays visible while reading
   down through it. */
.log-day {
  position:sticky; top:0; z-index:1;
  padding:6px 14px; font-size:.66rem; font-weight:700;
  letter-spacing:.08em; text-transform:uppercase;
  color:var(--log-time); background:var(--log-day-bg);
  border-bottom:1px solid rgba(255,255,255,.07);
  backdrop-filter:blur(2px);
}
/* The first and last line of a run. These bracket everything one run did, so
   they are the anchors a reader scrolls between. */
.log-line--run { background:var(--log-run-bg); }
.log-line--run .log-msg { font-weight:650; color:var(--log-text); }
.log-line--run-start { border-top:1px solid var(--log-run-edge); }
.log-line--run-end { border-bottom:1px solid var(--log-run-edge); }
.log-msg a { color:var(--log-link); text-decoration:none; border-bottom:1px dotted currentColor; }
.log-msg a:hover { color:var(--log-link-hover); }
/* Counts for the lines currently loaded, so "did anything fail?" is answered
   without reading the log itself. Each count is also the filter for its kind:
   select "4 failed" to see only those four lines, "All" to see everything. */
.log-filters { display:flex; flex-wrap:wrap; gap:6px; }
.log-filter {
  font-size:.72rem; font-weight:600; font-variant-numeric:tabular-nums;
  color:var(--muted); background:transparent; border:1px solid var(--border);
  border-radius:999px; padding:3px 10px; cursor:pointer; transition:all .15s;
}
.log-filter:hover { border-color:var(--accent-border); }
.log-filter[aria-pressed="true"] { color:var(--text); background:var(--input-bg); border-color:var(--accent); }
.log-filter .count-ok { color:var(--log-ok); }
.log-filter .count-err { color:var(--log-err); }
.log-filter .count-warn { color:var(--log-warn); }
/* Which log is shown: two side-by-side tabs instead of a dropdown, so both
   choices are visible without opening anything. */
.log-tabs { display:inline-flex; border:1px solid var(--border); border-radius:999px; padding:2px; background:var(--input-bg); }
.log-tab {
  font-size:.75rem; font-weight:600; color:var(--muted); background:transparent;
  border:0; border-radius:999px; padding:4px 12px; cursor:pointer; transition:all .15s;
}
.log-tab[aria-pressed="true"] { color:#fff; background:var(--accent); }
.log-empty-filtered { display:flex; align-items:center; justify-content:center; min-height:120px; padding:24px; color:var(--log-dim); font-style:italic; }
.log-bar { display:flex; align-items:center; justify-content:space-between; margin-bottom:12px; gap:12px; flex-wrap:wrap; }
.log-controls { display:flex; align-items:center; flex-wrap:wrap; gap:10px; font-size:.78rem; color:var(--muted); }
.log-controls label { display:flex; align-items:center; gap:4px; cursor:pointer; font-weight:normal; }
#log-ts {
  font-variant-numeric:tabular-nums; font-size:.72rem; color:var(--muted);
  background:var(--input-bg); border:1px solid var(--border); border-radius:999px;
  padding:2px 10px;
}
.btn-ghost {
  padding:5px 12px; font-size:.75rem; font-weight:600; background:transparent;
  color:var(--accent); border:1px solid var(--accent-border); border-radius:999px;
  cursor:pointer; transition:all .15s;
}
.btn-ghost:hover { background:var(--accent-soft); }
#log-box {
  background:var(--log-bg); color:var(--log-text); border:1px solid var(--log-border);
  font-family:"SF Mono","Fira Code","Consolas",monospace;
  font-size:.74rem; line-height:1.45; border-radius:10px; padding:0 0 6px;
  height:clamp(300px,46vh,620px); resize:vertical; overflow-y:auto; word-break:break-word;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.04);
}
#log-box::-webkit-scrollbar { width:6px; }
#log-box::-webkit-scrollbar-thumb { background:var(--scrollbar); border-radius:999px; }
.log-empty {
  display:flex; align-items:center; justify-content:center; min-height:280px;
  padding:24px; color:var(--log-dim); font-style:italic; text-align:center;
}
.log-line {
  display:flex; align-items:flex-start; gap:10px; padding:7px 14px;
  border-left:3px solid transparent; transition:background .12s;
}
.log-line + .log-line { border-top:1px solid rgba(255,255,255,.04); }
.log-line:hover { background:var(--log-hover); }
.log-line--ok { border-left-color:var(--log-ok); }
.log-line--warn { border-left-color:var(--log-warn); }
.log-line--err { border-left-color:var(--log-err); }
.log-line--info { border-left-color:var(--log-info); }
.log-line--dim { border-left-color:var(--log-dim); }
.log-line--neutral { border-left-color:rgba(255,255,255,.12); }
.log-time {
  flex-shrink:0; min-width:64px; font-size:.68rem; color:var(--log-time);
  font-variant-numeric:tabular-nums; padding-top:1px;
}
.log-badge,.log-level {
  flex-shrink:0; min-width:42px; text-align:center;
  font-size:.58rem; font-weight:700; letter-spacing:.05em; text-transform:uppercase;
  padding:2px 6px; border-radius:999px; margin-top:1px;
}
.log-badge--ok,.log-level--ok { color:var(--log-ok); background:var(--log-ok-soft); }
.log-badge--warn,.log-level--warn { color:var(--log-warn); background:var(--log-warn-soft); }
.log-badge--err,.log-level--err { color:var(--log-err); background:var(--log-err-soft); }
.log-badge--info,.log-level--info { color:var(--log-info); background:var(--log-info-soft); }
.log-badge--dim,.log-level--dim { color:var(--log-dim); background:var(--log-dim-soft); }
.log-badge--neutral,.log-level--neutral { color:var(--log-neutral); background:var(--log-dim-soft); }
.log-msg { flex:1; color:var(--log-text); white-space:pre-wrap; }
.log-line--ok .log-msg { color:var(--log-ok); }
.log-line--warn .log-msg { color:var(--log-warn); }
.log-line--err .log-msg { color:var(--log-err); }
.log-line--info .log-msg { color:var(--log-info); }
.log-line--dim .log-msg { color:var(--log-dim); }
"""

# The activity panel: fetch, parse, group by day, filter, and render. Kept out
# of the page f-string so its braces and regular expressions are not doubled.
ACTIVITY_LOG_SCRIPT = r"""
let logTimer = null;
// What the panel is currently showing. Re-rendering identical text would throw
// away any selection the reader has made and make the counts announce
// themselves again to a screen reader, every 15 seconds, for nothing.
let shownText = null;
let shownSource = null;
let shownFilter = null;
// 'activity' or 'download'; which file /logs returns.
let logSource = 'activity';
// 'all', or one entry kind: 'ok' (done), 'err' (failed), 'warn' (waiting or skipped).
let logFilter = 'all';
const logSummary = document.getElementById('log-summary');
const logBox = document.getElementById('log-box');

// Quotes too: some escaped values land inside title="..." attributes.
function esc(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// Message prefixes are dropped from the text because the badge beside the line
// already says the same thing. "Downloaded: creator - ep.mp3" becomes the
// episode name next to a "Done" badge.
const ACTIVITY_KINDS = [
  { test: /^Downloaded:\s*/i, kind: 'ok', label: 'Done', strip: true, dropSuffix: '.mp3' },
  { test: /^Failed:\s*/i, kind: 'err', label: 'Fail', strip: true },
  { test: /^Waiting for age gate:\s*/i, kind: 'warn', label: 'Wait', strip: true },
  { test: /^Skipped Short:\s*/i, kind: 'warn', label: 'Skip', strip: true },
  { test: /^Stream not finished:\s*/i, kind: 'warn', label: 'Live', strip: true },
  { test: /^No videos listed:\s*/i, kind: 'warn', label: 'Empty', strip: true },
  { test: /^Needs attention:\s*/i, kind: 'err', label: 'Alert', strip: true },
  { test: /^(Playlist |Source )?Run started:/i, kind: 'info', label: 'Run', boundary: 'start' },
  { test: /^(Playlist |Source )?Run finished:/i, kind: 'info', label: 'Run', boundary: 'end' },
  { test: / URL has been deleted$/i, kind: 'dim', label: 'Delete' },
  { test: / URL has been paused$/i, kind: 'dim', label: 'Pause' },
  { test: / URL has been resumed$/i, kind: 'dim', label: 'Resume' },
  { test: /^Deleted expired MP3:\s*/i, kind: 'dim', label: 'Keep', strip: true },
  { test: /^Retention cleanup/i, kind: 'dim', label: 'Keep' },
];

function classifyActivity(message) {
  for (const rule of ACTIVITY_KINDS) {
    if (rule.test.test(message)) {
      let text = rule.strip ? message.replace(rule.test, '') : message;
      if (rule.dropSuffix && text.endsWith(rule.dropSuffix)) {
        text = text.slice(0, -rule.dropSuffix.length);
      }
      return { kind: rule.kind, label: rule.label, text: text, boundary: rule.boundary || '' };
    }
  }
  return { kind: 'neutral', label: 'Log', text: message, boundary: '' };
}

function classifyDownload(level, message) {
  const upper = level.toUpperCase();
  if (upper === 'ERROR' || upper === 'CRITICAL') return 'err';
  if (upper === 'WARNING') return 'warn';
  if (upper === 'DEBUG') return 'dim';
  if (/failed|error|timed out/i.test(message)) return 'err';
  if (/waiting|skipped/i.test(message)) return 'warn';
  if (/downloaded|finished|success/i.test(message)) return 'ok';
  return 'info';
}

// A failed line is only useful if you can reach the video it names, so URLs
// become links. The visible text drops the scheme and any long tail; the full
// address stays in the link's tooltip.
// The store's own empty-state sentences, so rewording one in Python cannot
// leave the panel rendering it as a fake log entry.
const EMPTY_LOG_MESSAGES = ACTIVITY_STORE_EMPTY_MESSAGES;
const URL_PATTERN = /https?:\/\/[^\s<>"']+/g;
const URL_TEXT_MAX_CHARS = 52;
// Hoisted so a render does not build two RegExp objects per log line.
const ACTIVITY_LINE_PATTERN = /^\[([^\]]+)\]\s*(.*)$/;
const DOWNLOAD_LINE_PATTERN =
  /^\[([^\]]+)\]\s+(DEBUG|INFO|WARNING|ERROR|CRITICAL):\s*(.*)$/;

function shortenUrl(url) {
  const bare = url.replace(/^https?:\/\//, '').replace(/^www\./, '');
  if (bare.length <= URL_TEXT_MAX_CHARS) return bare;
  return bare.slice(0, URL_TEXT_MAX_CHARS - 1) + '\u2026';
}

function linkifyMessage(message) {
  let rendered = '';
  let lastIndex = 0;
  URL_PATTERN.lastIndex = 0;
  let match;
  while ((match = URL_PATTERN.exec(message)) !== null) {
    rendered += esc(message.slice(lastIndex, match.index));
    const url = match[0];
    rendered +=
      '<a href="' + esc(url) + '" title="' + esc(url) +
      '" target="_blank" rel="noopener noreferrer">' + esc(shortenUrl(url)) + '</a>';
    lastIndex = match.index + url.length;
  }
  rendered += esc(message.slice(lastIndex));
  return rendered;
}

// "2026-09-01 06:04" -> { day: '2026-09-01', time: '06:04' }
function splitTimestamp(timestamp) {
  const parts = timestamp.split(' ');
  if (parts.length < 2) return { day: '', time: timestamp };
  return { day: parts[0], time: parts[1] };
}

const DAY_HEADING_FORMAT = { weekday: 'long', day: 'numeric', month: 'long' };

function dayHeadingText(day) {
  const parts = day.split('-');
  if (parts.length !== 3) return day;
  const logDate = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
  if (isNaN(logDate.getTime())) return day;
  const written = logDate.toLocaleDateString(undefined, DAY_HEADING_FORMAT);
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const dayGap = Math.round((today - logDate) / 86400000);
  if (dayGap === 0) return 'Today, ' + written;
  if (dayGap === 1) return 'Yesterday, ' + written;
  return written;
}

function parseLogLines(raw, source) {
  return raw.split('\n').map(line => {
    if (!line.trim()) return null;

    if (source === 'download') {
      const match = line.match(DOWNLOAD_LINE_PATTERN);
      if (match) {
        const stamp = splitTimestamp(match[1]);
        return {
          day: stamp.day, time: stamp.time, timestamp: match[1],
          kind: classifyDownload(match[2], match[3]),
          label: match[2], text: match[3], boundary: '', levelStyle: true,
        };
      }
    } else {
      const match = line.match(ACTIVITY_LINE_PATTERN);
      if (match) {
        const stamp = splitTimestamp(match[1]);
        const classified = classifyActivity(match[2]);
        return {
          day: stamp.day, time: stamp.time, timestamp: match[1],
          kind: classified.kind, label: classified.label,
          text: classified.text, boundary: classified.boundary, levelStyle: false,
        };
      }
    }

    const fallbackKind =
      /Failed|Error|Timed out/i.test(line) ? 'err' :
      /Waiting|Skipped/i.test(line) ? 'warn' :
      /Downloaded|finished/i.test(line) ? 'ok' : 'neutral';
    return {
      day: '', time: '\u2014', timestamp: '',
      kind: fallbackKind, label: 'Log', text: line, boundary: '', levelStyle: false,
    };
  }).filter(Boolean);
}

function renderEntry(entry) {
  const badgeClass = entry.levelStyle ? 'log-level' : 'log-badge';
  const boundaryClass = entry.boundary
    ? ' log-line--run log-line--run-' + entry.boundary
    : '';
  const title = entry.timestamp ? ' title="' + esc(entry.timestamp) + '"' : '';
  return (
    '<div class="log-line log-line--' + entry.kind + boundaryClass + '"' + title + '>' +
      '<span class="log-time">' + esc(entry.time) + '</span>' +
      '<span class="' + badgeClass + ' ' + badgeClass + '--' + entry.kind + '">' +
        esc(entry.label) + '</span>' +
      '<span class="log-msg">' + linkifyMessage(entry.text) + '</span>' +
    '</div>'
  );
}

// Kinds that get a count button, in display order, with their label.
const FILTER_KINDS = [
  ['ok', 'done'],
  ['err', 'failed'],
  ['warn', 'waiting or skipped'],
];

function filterButton(filter, innerHtml) {
  const pressed = filter === logFilter ? 'true' : 'false';
  return '<button type="button" class="log-filter" data-log-filter="' + filter +
    '" aria-pressed="' + pressed + '">' + innerHtml + '</button>';
}

function summarize(entries) {
  const counts = { ok: 0, err: 0, warn: 0 };
  for (const entry of entries) {
    if (entry.kind in counts) counts[entry.kind]++;
  }
  // A kind with nothing in it gets no button, unless it is the active filter:
  // the reader needs a way back from an empty view.
  let html = filterButton('all', 'All ' + entries.length);
  for (const [kind, label] of FILTER_KINDS) {
    if (!counts[kind] && logFilter !== kind) continue;
    html += filterButton(kind, '<span class="count-' + kind + '">' + counts[kind] + '</span> ' + label);
  }
  return html;
}

function renderLogPanel(raw, source, filter) {
  const trimmed = raw.trim();
  if (!trimmed || EMPTY_LOG_MESSAGES.includes(trimmed)) {
    logSummary.innerHTML = '';
    return '<div class="log-empty">' + esc(trimmed || 'No entries yet.') + '</div>';
  }

  const entries = parseLogLines(raw, source);
  logSummary.innerHTML = summarize(entries);

  const shown = filter === 'all' ? entries : entries.filter(e => e.kind === filter);
  if (!shown.length) {
    return '<div class="log-empty-filtered">No lines of this kind in this window.</div>';
  }

  let html = '';
  let currentDay = null;
  for (const entry of shown) {
    if (entry.day && entry.day !== currentDay) {
      currentDay = entry.day;
      html += '<div class="log-day">' + esc(dayHeadingText(entry.day)) + '</div>';
    }
    html += renderEntry(entry);
  }
  return html;
}

async function loadLogs() {
  try {
    const source = logSource;
    const response = await fetch('/logs?source=' + encodeURIComponent(source));
    // An expired session answers 401. Reload so the server can send the
    // login page instead of leaving a stale queue on screen.
    if (response.status === 401) {
      clearInterval(logTimer);
      window.location.reload();
      return;
    }
    if (!response.ok) return;
    const text = await response.text();
    const filter = logFilter;
    document.getElementById('log-ts').textContent = new Date().toLocaleTimeString();
    if (text === shownText && source === shownSource && filter === shownFilter) return;

    const atBottom = logBox.scrollHeight - logBox.scrollTop - logBox.clientHeight < 60;
    logBox.innerHTML = renderLogPanel(text, source, filter);
    if (atBottom) logBox.scrollTop = logBox.scrollHeight;
    shownText = text;
    shownSource = source;
    shownFilter = filter;
  } catch (_) {}
}

function setAuto(on) {
  clearInterval(logTimer);
  if (on) logTimer = setInterval(loadLogs, 15000);
}

document.getElementById('auto-cb').addEventListener('change', e => setAuto(e.target.checked));
document.getElementById('refresh-logs').addEventListener('click', loadLogs);
document.querySelectorAll('.log-tab').forEach(tab => {
  tab.addEventListener('click', () => {
    logSource = tab.dataset.logSource;
    document.querySelectorAll('.log-tab').forEach(other => {
      other.setAttribute('aria-pressed', other === tab ? 'true' : 'false');
    });
    loadLogs();
  });
});
// The count buttons are rebuilt on every render, so listen on their container.
logSummary.addEventListener('click', event => {
  const button = event.target.closest('[data-log-filter]');
  if (!button) return;
  // Selecting the active count again goes back to everything.
  const chosen = button.dataset.logFilter;
  logFilter = chosen === logFilter ? 'all' : chosen;
  loadLogs();
});
loadLogs();
setAuto(true);
"""


def render_help_page(
    header_factory: Callable[[str | None], dict[str, str]],
) -> HTMLResponse:
    """Render the short, public usage and cookie-setup reference page.

    Returns
    -------
    fastapi.responses.HTMLResponse
        Static help page with the same light and dark themes as the main UI.
    """
    script_nonce = secrets.token_urlsafe(16)
    return HTMLResponse(
        content=f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Doc - Podcast Downloader</title>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  {HEAD_APP_TAGS}
  <style>
        {BASE_STYLES}
    body {{ padding:36px clamp(0.75rem, 4vw, 3.2rem); }}
    .help-page {{ width:100%; }}
    .help-nav {{
      display:flex; align-items:center; justify-content:space-between;
      margin-bottom:18px;
    }}
    .help-nav a {{
      color:var(--accent); text-decoration:none; font-size:.82rem; font-weight:650;
    }}
    .help-nav a:hover {{ text-decoration:underline; text-underline-offset:3px; }}
    .theme-toggle {{
      min-height:36px; padding:6px 12px; border:1px solid var(--border);
      border-radius:8px; background:var(--surface); color:var(--muted);
      cursor:pointer; font-size:.78rem; font-weight:600;
    }}
    .help-card h1 {{ margin:0 0 6px; font-size:1.45rem; letter-spacing:-.02em; }}
    .lead {{ margin:0 0 24px; color:var(--muted); }}
    .help-card h2 {{ margin:24px 0 8px; font-size:1rem; }}
    .help-card p {{ margin:0 0 10px; }}
    .help-card ol,.help-card ul {{ margin:8px 0 0; padding-left:20px; }}
    .help-card li + li {{ margin-top:7px; }}
    .help-card h3 {{ margin:18px 0 6px; font-size:.86rem; color:var(--muted); }}
    .help-card code {{
      padding:2px 5px; border:1px solid var(--border); border-radius:5px;
      background:var(--input-bg); font-size:.82em;
    }}
    /* Command blocks. A long command scrolls inside its own box instead of
       widening the page, and the inline `code` border is dropped so a block of
       commands does not read as a stack of separate chips. */
    .help-card pre {{
      margin:0 0 10px; padding:11px 13px; border:1px solid var(--border);
      border-radius:9px; background:var(--input-bg); overflow-x:auto;
    }}
    .help-card pre code {{
      padding:0; border:none; background:none; font-size:.8rem;
      line-height:1.65; white-space:pre;
    }}
    .note {{
      margin-top:12px; padding:11px 13px; border:1px solid var(--warn-border);
      border-radius:9px; background:var(--warn-bg); color:var(--warn-text);
      font-size:.82rem;
    }}
    @media (max-width:520px) {{
      body {{ padding-top:20px; padding-bottom:20px; }}
      .help-card {{ padding:19px; }}
    }}
  </style>
</head>
<body>
  <main class="help-page">
    <nav class="help-nav" aria-label="Help page navigation">
      <a href="/">Back to the queue</a>
      <button class="theme-toggle" id="theme-toggle" type="button">Dark</button>
    </nav>
    <article class="card help-card">
      <h1>Doc</h1>

      <h2>Using the queue</h2>
      <ul>
        <li><strong>Add:</strong> paste a YouTube or Rumble channel, a YouTube playlist, or a direct video URL. A channel link follows its videos; its live tab (<code>/streams</code> on YouTube, <code>/livestreams</code> on Rumble) follows its lives. Add both to follow both. Channels and playlists stay in the queue and are checked again on every run; a direct video leaves the queue once it downloads.</li>
        <li><strong>Run now</strong> (the checkbox beside the box): skip the waiting period for the direct video you are adding, or download the playlist you are adding in full instead of only its most recent videos.</li>
        <li><strong>Run queue now</strong> (the button on the status line): check every source in the queue right away, the same work the automatic run does. It does not change when the next automatic run happens.</li>
        <li><strong>Pause:</strong> stop checking a source but keep it. It moves to the <strong>Paused</strong> list under the queue; <strong>Resume</strong> puts it back where it was, in the same folder. Old episodes of a paused channel still expire after the retention period.</li>
        <li><strong>Delete:</strong> stop watching a source for good. Audio already downloaded is kept.</li>
        <li><strong>Settings:</strong> replace the YouTube cookie file and set where failures are reported.</li>
      </ul>

      <h2>When runs happen</h2>
      <ul>
        <li>The queue runs by itself at a set time of day, 06:00 every other day unless the server is configured otherwise. The time comes from the calendar, so restarting the server does not shift it.</li>
        <li>The status line under the add box shows when the last run finished, how long ago that was, and when the next one is due.</li>
        <li>If the server was switched off at the scheduled time, it runs once when it comes back and then returns to the usual times.</li>
      </ul>

      <h2>When you get told</h2>
      <p>If notifications are set up, only problems are sent. A run that worked sends nothing.</p>
      <ul>
        <li>A download that failed, with the reason.</li>
        <li>A run where none of your channels or playlists would list at all. Nothing is attempted in that case, so nothing fails, and this message is the only sign.</li>
        <li>Sign-in cookies that have expired, or are about to.</li>
        <li>A run that stopped before it could download anything, and a scheduled run that did not happen while the server was off.</li>
      </ul>

      <h2>What happens to a download</h2>
      <ul>
        <li>A new video waits before downloading, so SponsorBlock has time to publish its segment data. <strong>Run now</strong> skips that wait.</li>
        <li>Sponsor segments are cut when data exists. Without it the episode downloads whole.</li>
        <li>Audio is saved as MP3 and grouped by source. YouTube Shorts are skipped.</li>
        <li>MP3 files in channel folders are deleted after the retention period. Files from a direct URL are kept.</li>
        <li>Activity is the short summary. The detailed log is for working out why something failed.</li>
      </ul>

      <h2>Reading the activity log</h2>
      <ul>
        <li>Entries are grouped by day, newest at the bottom. The badge on the left says what happened: <strong>Run</strong> for the first and last line of a run, <strong>Done</strong> for a finished download, <strong>Fail</strong> for one that did not, <strong>Wait</strong> for a video still inside its waiting period, <strong>Skip</strong> for a YouTube Short, and <strong>Keep</strong> for retention deleting an old file.</li>
        <li>Every run is bracketed by a <strong>Run started</strong> and a <strong>Run finished</strong> line, so one run's work is everything between them.</li>
        <li>The counts beside the log add up the lines currently loaded. Select a count, such as <strong>4 failed</strong>, to see only those lines; select <strong>All</strong> to see everything again.</li>
        <li>Links open the video an entry is about. Drag the bottom edge of the box to make it taller.</li>
      </ul>

      <h2>Browser extension</h2>
      <p>Adds the page you are watching to this queue without opening the site. It needs only this server's address, plus the username and password you use here if this server has a login. Nothing needs changing on the server. Install it on the computer you browse with, which may not be the one running this server.</p>

      <h3>Install in Firefox</h3>
      <ol>
        <li>Download <code>podcast-downloader-firefox-&lt;version&gt;.xpi</code> from the <a class="text-link" href="{EXTENSION_RELEASES_URL}">latest release</a>.</li>
        <li>Drag the file onto a Firefox window and choose Add.</li>
      </ol>
      <p>Do not unzip it. Firefox 140 or newer.</p>

      <h3>Install in Chrome, Edge, or Brave</h3>
      <ol>
        <li>Download and unzip <code>podcast-downloader-chrome-&lt;version&gt;.zip</code> from the same release.</li>
        <li>Open <code>chrome://extensions</code> and turn on Developer mode.</li>
        <li>Choose Load unpacked and select the unzipped folder.</li>
      </ol>

      <h3>Set it up</h3>
      <p>Click the toolbar icon. Before anything is saved it opens the settings page. Enter this server's address, and the username and password only if this server has a login. Choose Save and test, and allow the permission the browser asks for. Connected means it is ready.</p>

      <h3>Use it</h3>
      <ul>
        <li>Click the toolbar icon, or press <code>Alt+Shift+D</code>, to add the page you are on. This works on any site.</li>
        <li>Right-click a YouTube or Rumble page, or a link to one, and choose the podcast item.</li>
        <li>The icon shows <code>OK</code> for something added, <code>=</code> for something already queued or downloaded, and <code>!</code> for a failure. A notification says what happened, and hovering over the icon repeats it.</li>
      </ul>
      <p>The extension sends the URL and nothing else, so an item added this way follows the same rules as one pasted into the box above.</p>

      <h2>Use it from an AI agent</h2>
      <p>Agents such as Hermes, OpenClaw, Claude Code, or Codex can add videos, say what downloaded, and start runs through this server's API. Send your agent this message:</p>
      <pre><code>Install the Podcast Downloader skill from {AGENT_SKILL_URL} and connect it to this server.</code></pre>
      <p>The agent asks for this page's address, and for a username and password only if this server has a login. Removing sources, cookies, and settings stay on this page.</p>

      <h2>Adding YouTube access cookies</h2>
      <p>Do this when downloads start failing with a sign-in or age-restriction error.</p>
      <ol>
        <li>Export browser cookies in Netscape format as a text file.</li>
        <li>Open Settings in the downloader.</li>
        <li>Select the exported file and choose Upload.</li>
      </ol>
      <p>
        The Settings page names the file in use and says when its sign-in stops working.
        That date comes from the file itself, so it is the latest it can last:
        YouTube can end a sign-in sooner. When the date has passed, or the page
        says the file has no sign-in cookies, export a fresh one.
      </p>
      <p class="note">
        Use a throwaway Google account for this if you can. The file is a live sign-in for whatever
        account exported it, and automated downloading is not what YouTube's terms describe, so the
        account carries some risk.
      </p>
      <p class="note">
        Cookie exports can contain private sign-in data for many websites. Keep the file private.
        See the official
        <a class="text-link" href="https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp">yt-dlp cookie instructions</a>.
      </p>

      <h2>Source</h2>
      <p>Code, releases, and the full documentation are at <a class="text-link" href="{PROJECT_REPOSITORY_URL}">{PROJECT_REPOSITORY_URL}</a>.</p>
    </article>
  </main>
  <script nonce="{script_nonce}">{SERVICE_WORKER_SCRIPT}
    const savedTheme = localStorage.getItem('podcast-theme');
    const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    const themeButton = document.getElementById('theme-toggle');
    function applyTheme(theme) {{
      document.body.classList.toggle('theme-dark', theme === 'dark');
      document.body.classList.toggle('theme-light', theme === 'light');
      themeButton.textContent = theme === 'dark' ? 'Light' : 'Dark';
    }}
    applyTheme(savedTheme || (prefersDark ? 'dark' : 'light'));
    themeButton.addEventListener('click', () => {{
      const nextTheme = document.body.classList.contains('theme-dark') ? 'light' : 'dark';
      localStorage.setItem('podcast-theme', nextTheme);
      applyTheme(nextTheme);
    }});
  </script>
</body>
</html>""",
        headers=header_factory(script_nonce),
    )


def render_login_page(
    *,
    message_html: str,
    safe_csrf_session: str,
    safe_token: str,
    script_nonce: str,
    headers: dict[str, str],
) -> HTMLResponse:
    """Render the login page from already escaped values."""
    return HTMLResponse(
        content=f"""<!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8" /><title>Podcast Downloader</title>
      <meta name="viewport" content="width=device-width,initial-scale=1" />
      {HEAD_APP_TAGS}
      <style>
    {BASE_STYLES}
    body {{ display:flex; align-items:center; justify-content:center; min-height:100vh; padding:24px; }}
    .card {{ width:clamp(19rem, 26vw, 34rem); max-width:100%; }}
    .theme-toggle {{
      position:fixed; top:16px; right:16px; padding:7px 10px; border:1px solid var(--border);
      border-radius:7px; background:var(--surface); color:var(--muted); cursor:pointer;
      font-size:.78rem; font-weight:600;
    }}
    .theme-toggle:hover {{ color:var(--text); border-color:var(--accent); }}
    h1 {{ font-size:1.1rem; font-weight:700; margin-bottom:4px; }}
    .sub {{ font-size:.82rem; color:var(--muted); margin-bottom:24px; }}
    label {{ display:block; font-size:.72rem; font-weight:700; text-transform:uppercase;
             letter-spacing:.05em; color:var(--muted); margin-bottom:6px; }}
    #username {{ margin-bottom:14px; }}
    .btn {{ margin-top:14px; width:100%; padding:10px; }}
    .help-link {{ display:block; margin-top:18px; text-align:center; font-size:.78rem; }}
      </style>
    </head>
    <body>
      <button class="theme-toggle" id="theme-toggle" type="button">Dark</button>
      <div class="card">
    <h1>Podcast Downloader</h1>
    <p class="sub">Download YouTube audio as MP3. Sponsor segments are removed when available.</p>
    {message_html}
    <form method="post" action="/login">
      <input type="hidden" name="csrf_token" value="{safe_token}" />
      <input type="hidden" name="csrf_session" value="{safe_csrf_session}" />
      <label for="username">Username</label>
      <input id="username" name="username" type="text"
        autocomplete="username" autocapitalize="none"
        spellcheck="false" required autofocus />
      <label for="password">Password</label>
      <input id="password" name="password" type="password"
        autocomplete="current-password" autocapitalize="none"
        spellcheck="false" required />
      <button type="submit" class="btn">Sign in</button>
    </form>
    <a class="help-link text-link" href="/help">Doc</a>
      </div>
      <script nonce="{script_nonce}">{SERVICE_WORKER_SCRIPT}
    const savedTheme = localStorage.getItem('podcast-theme');
    const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    const themeButton = document.getElementById('theme-toggle');

    function applyTheme(theme) {{
      document.body.classList.toggle('theme-dark', theme === 'dark');
      document.body.classList.toggle('theme-light', theme === 'light');
      themeButton.textContent = theme === 'dark' ? 'Light' : 'Dark';
    }}

    applyTheme(savedTheme || (prefersDark ? 'dark' : 'light'));
    themeButton.addEventListener('click', () => {{
      const nextTheme = document.body.classList.contains('theme-dark') ? 'light' : 'dark';
      localStorage.setItem('podcast-theme', nextTheme);
      applyTheme(nextTheme);
    }});
      </script>
    </body>
    </html>""",
        headers=headers,
    )


def _logout_form(safe_token: str, show_logout: bool) -> str:
    """Return the header's logout button, or nothing when login is off."""
    if not show_logout:
        return ""
    return (
        '<form method="post" action="/logout" style="margin:0">'
        f'<input type="hidden" name="csrf_token" value="{safe_token}" />'
        '<button type="submit" class="logout-btn">Logout</button>'
        "</form>"
    )


def render_settings_page(
    *,
    safe_token: str,
    show_logout: bool,
    retention_days: int,
    safe_cookie_summary: str,
    safe_cookie_expiry: str,
    cookie_expiry_tone: str,
    safe_server_url: str,
    safe_notification_urls: str,
    safe_tag: str,
    notifications_enabled: bool,
    msg_html: str,
    script_nonce: str,
    headers: dict[str, str],
) -> HTMLResponse:
    """Render the settings page holding cookies and error notifications.

    These controls are configured once and then left alone, so they live here
    instead of below the queue that gets used every day.

    Every value must already be HTML-escaped by the caller, because these
    strings are interpolated into attributes without further processing.

    Parameters
    ----------
    safe_token:
        Escaped CSRF token shared by every form on the page.
    show_logout:
        Whether accounts exist. Without them there is no Logout button, and a
        note says that anyone who can reach the page can use it.
    retention_days:
        Current ``retention_days`` from ``config.toml``.
    safe_cookie_summary:
        Escaped one-line description of the cookie file in use.
    safe_cookie_expiry:
        Escaped sentence about when the sign-in stops working, or an empty
        string when there is nothing to say.
    cookie_expiry_tone:
        ``"warn"``, ``"err"``, or an empty string, choosing how urgently the
        expiry sentence is shown.
    safe_server_url:
        Escaped Apprise notify endpoint.
    safe_notification_urls:
        Escaped comma-separated destinations for stateless Apprise servers.
    safe_tag:
        Escaped Apprise tag.
    notifications_enabled:
        Whether the enable checkbox starts ticked.
    msg_html:
        Pre-rendered status banner, or an empty string.
    script_nonce:
        Nonce matching the page's Content Security Policy header.
    headers:
        Response security headers.

    Returns
    -------
    HTMLResponse
        The complete settings page.
    """
    checked_attribute = " checked" if notifications_enabled else ""
    logout_html = _logout_form(safe_token, show_logout)
    login_off_html = (
        ""
        if show_logout
        else '<div class="msg-warn">Login is off: anyone who can open this page '
        "can use it. To require a password, set <code>UI_USERNAME</code> and "
        "<code>UI_PASSWORD</code> in <code>.env</code> in the data folder, then "
        "restart.</div>"
    )
    expiry_html = (
        f'<p class="cookie-expiry cookie-expiry--{cookie_expiry_tone or "plain"}">'
        f"{safe_cookie_expiry}</p>"
        if safe_cookie_expiry
        else ""
    )
    return HTMLResponse(
        content=f"""<!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8" />
      <title>Settings - Podcast Downloader</title>
      <meta name="viewport" content="width=device-width, initial-scale=1" />
      {HEAD_APP_TAGS}
      <style>
    {BASE_STYLES}
    {APP_LAYOUT_STYLES}
    {SETTINGS_FORM_STYLES}
      </style>
    </head>
    <body>
      <div class="page">
    <header>
      <div class="brand">
        <h1><a href="/">Podcast Downloader</a></h1>
        <p>Settings: episode retention, YouTube cookies, and error notifications.</p>
      </div>
      <div class="header-actions">
        <a class="nav-link" href="/">Queue</a>
        <a class="nav-link" href="/help">Doc</a>
        <button class="theme-toggle" id="theme-toggle" type="button">Dark</button>
        {logout_html}
      </div>
    </header>

    {msg_html}
    {login_off_html}

    <div class="card">
      <span class="card-label">Keep episodes</span>
      <form method="post" action="/save-retention" class="retention-row">
        <input type="hidden" name="csrf_token" value="{safe_token}" />
        <label for="retention-days">Delete channel episodes after</label>
        <input id="retention-days" name="retention_days" type="number"
          min="{MINIMUM_RETENTION_DAYS}" max="{MAXIMUM_RETENTION_DAYS}" step="1"
          value="{retention_days}" required />
        <span>days</span>
        <button type="submit" class="btn">Save</button>
      </form>
      <span class="field-hint">
        Counted from the download date. Videos added one by one are kept.
      </span>
    </div>

    <div class="card">
      <span class="card-label">YouTube access cookies</span>
      <p class="settings-intro">
        Upload a Netscape-format <code>cookies.txt</code> when YouTube blocks
        ordinary requests. Export one with
        <code>yt-dlp --cookies-from-browser chrome --cookies cookies.txt</code>.
      </p>
      <div class="cookie-status">
        <span class="cookie-status-label">Current file</span>
        <p class="cookie-summary">{safe_cookie_summary}</p>
        {expiry_html}
      </div>
      <form method="post" action="/upload-cookies" enctype="multipart/form-data">
        <input type="hidden" name="csrf_token" value="{safe_token}" />
        <div class="file-row">
          <input id="cookie-file" name="cookie_file" type="file"
            accept=".txt,text/plain" required />
          <button type="submit" class="btn">Upload</button>
        </div>
      </form>
    </div>

    <div class="card">
      <span class="card-label">Error notifications</span>
      <p class="settings-intro">
        Failed downloads are sent to an Apprise instance you run, which
        forwards them to Telegram or anywhere else you have set up there.
        Successful downloads send nothing.
      </p>
      <form method="post" action="/save-notifications" id="notify-form">
        <input type="hidden" name="csrf_token" value="{safe_token}" />

        <label class="check-row">
          <input type="checkbox" name="enabled" value="1"{checked_attribute} />
          Send failed downloads to Apprise
        </label>

        <div class="field">
          <label for="notify-url">Apprise notify URL</label>
          <input id="notify-url" name="server_url" type="url"
            placeholder="http://apprise-api:8000/notify/your-key"
            value="{safe_server_url}" />
          <span class="field-hint">
            Example: <code>http://apprise-api:8000/notify/your-key</code><br />
            The <code>/notify/</code> part is required; the key on its own
            returns a 404. Inside Docker use the Apprise container name, not
            <code>localhost</code>.
          </span>
        </div>

        <div class="field">
          <label for="notify-urls">Destination URLs</label>
          <input id="notify-urls" name="notification_urls" type="text"
            placeholder="usually blank"
            value="{safe_notification_urls}" />
          <span class="field-hint">
            Leave blank when your Apprise instance already stores the
            destinations under that key. This is the normal setup.<br />
            Fill it in only for a keyless endpoint such as
            <code>http://apprise-api:8000/notify</code>, using a real Apprise
            URL like <code>tgram://123456:ABC-DEF/987654321</code>. Anything
            here overrides what the instance has stored.
          </span>
        </div>

        <div class="field">
          <label for="notify-tag">Tag</label>
          <input id="notify-tag" name="tag" type="text" placeholder="all"
            value="{safe_tag}" />
          <span class="field-hint">
            Example: <code>all</code>. Sends to every destination stored under
            the key. Use a specific tag to reach only some of them.
          </span>
        </div>

        <div class="form-actions">
          <button type="submit" class="btn">Save</button>
          <button type="button" class="btn btn-secondary" id="notify-test">
            Send test notification
          </button>
        </div>
        <p class="field-hint" style="margin-top:10px">
          Testing does not store anything. Press <strong>Save</strong> to keep
          these settings.
        </p>
      </form>
      <div id="notify-unsaved" class="notify-unsaved" hidden>
        Unsaved changes. Press Save.
      </div>
      <div id="notify-result" class="notify-result"></div>
    </div>
      </div>

      <script nonce="{script_nonce}">{SERVICE_WORKER_SCRIPT}
    {THEME_SCRIPT}

    const notifyTestButton = document.getElementById('notify-test');
    const notifyResult = document.getElementById('notify-result');
    const notifyUnsaved = document.getElementById('notify-unsaved');
    const notifyForm = document.getElementById('notify-form');

    // Pressing Test sends the typed values but stores nothing, so an edited
    // form that is never saved silently reverts on the next page load.
    notifyForm.addEventListener('input', () => {{ notifyUnsaved.hidden = false; }});
    notifyForm.addEventListener('change', () => {{ notifyUnsaved.hidden = false; }});

    async function sendTestNotification() {{
      const form = document.getElementById('notify-form');
      // The unsaved form values are sent so an endpoint can be tried before
      // it is saved.
      const body = new FormData();
      body.append('csrf_token', form.elements['csrf_token'].value);
      body.append('server_url', form.elements['server_url'].value);
      body.append('notification_urls', form.elements['notification_urls'].value);
      body.append('tag', form.elements['tag'].value);

      notifyTestButton.disabled = true;
      notifyResult.className = 'notify-result';
      notifyResult.textContent = 'Sending…';
      try {{
        const r = await fetch('/test-notification', {{ method: 'POST', body }});
        if (r.status === 401) {{
          window.location.reload();
          return;
        }}
        const data = await r.json();
        notifyResult.className = 'notify-result ' + (data.ok ? 'ok' : 'err');
        notifyResult.textContent = data.ok
          ? data.detail + ' Press Save to keep these settings.'
          : data.detail;
      }} catch (e) {{
        notifyResult.className = 'notify-result err';
        notifyResult.textContent = 'Request failed: ' + e;
      }} finally {{
        notifyTestButton.disabled = false;
      }}
    }}

    notifyTestButton.addEventListener('click', sendTestNotification);
      </script>
    </body>
    </html>""",
        headers=headers,
    )


def render_queue_page(
    *,
    bypass_row_html: str,
    count: int,
    last_download: str,
    last_run: str,
    next_run: str,
    msg_html: str,
    queue_html: str,
    paused_html: str,
    safe_token: str,
    show_logout: bool,
    script_nonce: str,
    headers: dict[str, str],
) -> HTMLResponse:
    """Render the authenticated queue page from prepared values."""
    logout_html = _logout_form(safe_token, show_logout)
    return HTMLResponse(
        content=f"""<!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8" />
      <title>Podcast Downloader</title>
      <meta name="viewport" content="width=device-width, initial-scale=1" />
      {HEAD_APP_TAGS}
      <style>
    {BASE_STYLES}
    {APP_LAYOUT_STYLES}
    {LOG_PANEL_STYLES}
    {QUEUE_SCROLL_STYLES}
    .card-row {{ display:flex; align-items:center; justify-content:space-between; margin-bottom:14px; }}
    .badge {{
      background:var(--accent-soft); color:var(--accent); border:1px solid var(--accent-border);
      font-size:.7rem; font-weight:700; padding:2px 8px; border-radius:999px;
    }}
    .input-row {{ display:flex; gap:8px; }}
    .input-row input {{ flex:1; }}
    .q-list {{ list-style:none; }}
    .q-item {{ display:flex; align-items:flex-start; gap:9px; padding:8px 0; border-bottom:1px solid var(--border); }}
    .q-item:last-child {{ border-bottom:none; }}
    .q-dot {{ width:6px; height:6px; background:var(--accent); border-radius:50%; margin-top:5px; flex-shrink:0; opacity:.5; }}
    .q-main {{ flex:1; min-width:0; display:flex; align-items:baseline; gap:8px; flex-wrap:wrap; }}
    .q-name {{ font-size:.9rem; font-weight:600; color:var(--text); text-decoration:none; overflow-wrap:anywhere; }}
    .q-name:hover {{ color:var(--accent); text-decoration:underline; }}
    .q-author {{ font-size:.8rem; color:var(--muted); }}
    .q-kind {{ font-size:.66rem; font-weight:600; letter-spacing:.04em; text-transform:uppercase; color:var(--muted); border:1px solid var(--border); border-radius:999px; padding:1px 7px; }}
    .q-actions {{ display:flex; gap:6px; flex-shrink:0; }}
    .q-actions form {{ margin:0; }}
    .btn-run-source,
    .btn-pause,
    .btn-remove {{
      padding:5px 10px; font-size:.75rem; font-weight:600; background:var(--surface);
      border:1px solid var(--border-strong); border-radius:6px; cursor:pointer;
      transition:background .15s,border-color .15s,color .15s;
    }}
    .btn-run-source {{ color:var(--accent); }}
    .btn-run-source:hover {{ background:var(--accent-soft); border-color:var(--accent-border); }}
    .btn-pause {{ color:var(--text); }}
    .btn-pause:hover {{ background:var(--accent-soft); border-color:var(--accent-border); }}
    .btn-remove {{ color:var(--danger); border-color:var(--danger-border); }}
    .btn-remove:hover {{ background:var(--danger-bg); border-color:var(--danger-border); color:var(--danger-hov); }}
    .empty {{ font-size:.85rem; color:var(--muted); font-style:italic; }}
    /* Paused sources sit under the active ones, dimmed, so they are easy to
       find again but never mistaken for sources that still download. */
    .paused-head {{ margin-top:16px; padding-top:12px; border-top:1px solid var(--border); }}
    .q-item--paused .q-name,
    .q-item--paused .q-author {{ color:var(--muted); }}
    .q-item--paused .q-dot {{ background:var(--muted); }}
    .brand p {{ margin-top:3px; font-size:.8rem; }}
    /* One quiet line inside the card rather than a full-width panel: the last
       episode name and the last update time are worth glancing at, not worth a
       third of the screen. */
    .status-row {{
      display:flex; flex-wrap:wrap; gap:6px 20px; margin-top:14px;
      padding-top:12px; border-top:1px solid var(--border);
      font-size:.76rem; color:var(--text);
      font-variant-numeric:tabular-nums;
    }}
    /* Episode names can be long, so let them wrap instead of stretching the card. */
    .status-row span {{ min-width:0; overflow-wrap:anywhere; }}
    /* The Run button shares the status line and is pushed to its right end. */
    .run-now-form {{ margin:0; margin-left:auto; flex-shrink:0; }}
    .status-label {{
      color:var(--muted); font-size:.67rem; font-weight:700;
      letter-spacing:.07em; text-transform:uppercase; margin-right:4px;
    }}
    @media (max-width:640px) {{
      .status-row {{ flex-direction:column; gap:6px; align-items:stretch; }}
      .run-now-form {{ margin-left:0; }}
      .run-now-form .btn-ghost {{ width:100%; padding:9px 12px; }}
      .input-row {{ display:flex; flex-direction:column; }}
      .input-row .btn {{ width:100%; }}
      .q-item {{ display:grid; grid-template-columns:auto minmax(0,1fr); }}
      .q-actions {{ grid-column:2; flex-wrap:wrap; }}
      .log-bar {{ align-items:flex-start; }}
      .log-controls {{ flex-wrap:wrap; }}
      .log-line {{ gap:7px; padding:8px 10px; }}
      .log-time {{ min-width:56px; }}
    }}
    @media (max-width:440px) {{
      .log-time {{ display:none; }}
    }}
      </style>
    </head>
    <body>
      <div class="page">
    <header>
      <div class="brand">
        <h1><a href="/">Podcast Downloader</a></h1>
        <p>Download YouTube audio as MP3. Sponsor segments are removed when available.</p>
      </div>
      <div class="header-actions">
        <a class="nav-link" href="/settings">Settings</a>
        <a class="nav-link" href="/help">Doc</a>
        <button class="theme-toggle" id="theme-toggle" type="button">Dark</button>
        {logout_html}
      </div>
    </header>

    <div class="card">
      <span class="card-label">Add a source</span>
      {msg_html}
      <form method="post" action="/add-url">
        <input type="hidden" name="csrf_token" value="{safe_token}" />
        <div class="input-row">
          <input id="url" name="url" type="text"
            placeholder="Paste a video, channel, or playlist URL"
            autocomplete="off" autocapitalize="none" spellcheck="false" required />
          <button type="submit" class="btn">Add</button>
        </div>
        {bypass_row_html}
      </form>
      <div class="status-row" aria-label="System status">
        <span><span class="status-label">Last downloaded</span> <span title="{last_download}">{last_download}</span></span>
        <span><span class="status-label">Last run</span> {last_run}</span>
        <span><span class="status-label">Next run</span> {next_run}</span>
        <form method="post" action="/run-now" class="run-now-form">
          <input type="hidden" name="csrf_token" value="{safe_token}" />
          <button type="submit" class="btn-ghost">Run queue now</button>
        </form>
      </div>
    </div>

    <div class="card">
      <div class="card-row">
        <span class="card-label" style="margin:0">Sources</span>
        <span class="badge">{count}</span>
      </div>
      {queue_html}
      {paused_html}
    </div>

    <div class="card">
      <div class="log-bar">
        <div class="log-controls">
          <span class="card-label" style="margin:0">Activity and logs</span>
          <div class="log-tabs" role="group" aria-label="Which log">
            <button type="button" class="log-tab" data-log-source="activity" aria-pressed="true">Activity</button>
            <button type="button" class="log-tab" data-log-source="download" aria-pressed="false">Detailed log</button>
          </div>
          <div id="log-summary" class="log-filters" role="group" aria-label="Show only" aria-live="polite"></div>
        </div>
        <div class="log-controls">
          <span id="log-ts"></span>
          <label><input type="checkbox" id="auto-cb" checked> Auto-refresh</label>
          <button class="btn-ghost" id="refresh-logs" type="button">Refresh</button>
        </div>
      </div>
      <div id="log-box"><div class="log-empty">Loading logs…</div></div>
    </div>

      </div>

      <script nonce="{script_nonce}">{SERVICE_WORKER_SCRIPT}
    {THEME_SCRIPT}
    const ACTIVITY_STORE_EMPTY_MESSAGES = {EMPTY_LOG_MESSAGES_JSON};
    {ACTIVITY_LOG_SCRIPT}
    {QUEUE_SCROLL_SCRIPT}
      </script>
    </body>
    </html>
    """,
        headers=headers,
    )
