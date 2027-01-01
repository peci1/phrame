"""The single-page web UI, rendered per language.

A phone-first page with four tabs. **Photos** (the default): the current photo
fills the screen with previous / play-pause / next / interval controls and swipe
navigation. **Events**: the indexed events, one tap to show just one event.
**Sources**: what feeds the library. **Wi-Fi**: the current connection and the
networks in range, with a connect form. Every user-visible string comes from
:mod:`.i18n` (the page is Czech on the frame); the JavaScript gets the translated
strings as a JSON object.

The template uses ``__TOKEN__`` placeholders filled with :meth:`str.replace`
rather than ``str.format``/f-strings, so the JavaScript's braces need no
escaping.
"""

from __future__ import annotations

import json

from .i18n import LANGUAGE, t

_TEMPLATE = """<!DOCTYPE html>
<html lang="__LANG__">
<head>
<meta charset="utf-8">
<meta name="viewport"
      content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<title>__TITLE__</title>
<style>
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html, body { height: 100%; }
  body {
    margin: 0; background: #000; color: #fff;
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
    display: flex; flex-direction: column; overflow: hidden;
    touch-action: manipulation;
  }
  #tabs { flex: 0 0 auto; display: flex; background: #141414; }
  #tabs button {
    flex: 1 1 0; padding: 0.75rem 0.5rem; background: transparent; border: 0;
    border-bottom: 3px solid transparent; color: #9a9a9a; font-size: 1rem; cursor: pointer;
  }
  #tabs button.active { color: #fff; border-bottom-color: #4a9eff; }
  .view { display: none; flex: 1 1 auto; min-height: 0; flex-direction: column; }
  .view.active { display: flex; }

  /* -- photos tab -- */
  #stage {
    flex: 1 1 auto; position: relative; min-height: 0;
    display: flex; align-items: center; justify-content: center; touch-action: none;
  }
  #photo { max-width: 100%; max-height: 100%; object-fit: contain; display: block; }
  #notice {
    position: absolute; inset: 0; display: none;
    align-items: center; justify-content: center; text-align: center;
    color: #999; font-size: 1.1rem; padding: 1rem;
  }
  /* single-event vs whole-library: a linked pair of toggle buttons acting as
     radio buttons; the frame's own focus decides the active side, so a
     physical button or the Sources tab moving it shows up here too */
  #play-mode-toggle {
    flex: 0 0 auto; display: flex; justify-content: center; padding: 0.4rem 0.4rem 0;
  }
  .mode-btn {
    padding: 0.5rem 1.3rem; font-size: 0.95rem; background: #1d1d1d; color: #9a9a9a;
    border: 1px solid #333; cursor: pointer;
  }
  .mode-btn:first-child { border-radius: 10px 0 0 10px; }
  .mode-btn + .mode-btn { border-left: 0; border-radius: 0 10px 10px 0; }
  .mode-btn.active { background: #4a9eff; border-color: #4a9eff; color: #fff; }
  .mode-btn:disabled { opacity: 0.4; }
  /* the events tab's ordering toggle reuses .mode-btn: its own row at the top
     of the list it orders, so the pair reads as one control */
  #events-sort-toggle { flex: 0 0 auto; display: flex; justify-content: center; }
  /* the first/last jump buttons: shown only while one event plays */
  #controls .jump { display: none; }
  #controls .jump.shown { display: flex; }
  /* the focused event's name, or the whole-library text */
  #play-mode {
    flex: 0 0 auto; text-align: center; color: #9a9a9a; font-size: 0.85rem;
    min-height: 1.2rem; padding: 0.15rem 0.5rem;
  }
  #controls {
    flex: 0 0 auto; display: flex; align-items: center; justify-content: space-around;
    background: #141414; padding: 0.4rem 0.25rem calc(0.4rem + env(safe-area-inset-bottom));
  }
  #controls button {
    appearance: none; border: 0; background: transparent; color: #fff;
    font-size: 1.9rem; line-height: 1; padding: 0.6rem;
    min-width: 64px; min-height: 56px; border-radius: 12px; cursor: pointer;
    /* the glyphs are inline SVG, centred in the button */
    display: flex; align-items: center; justify-content: center;
  }
  #controls button:active { background: #2c2c2c; }
  /* the inline-SVG control icons, sized in em so they scale with the button's
     font-size and stay monochrome via currentColor (see the template comment) */
  #controls button svg { width: 1.3em; height: 1.3em; }
  /* an action the frame is still working on: the engine takes seconds to
     answer while it converts photos, and without this a tap reads as ignored */
  button.busy { opacity: 0.45; pointer-events: none; }
  /* the interval is a dropdown, not a cycle: the six steps are one tap away
     and the current one is always visible instead of hidden behind five taps */
  /* No caret glyph beside the clock: the picker below is invisible and covers
     the whole button, so the system's own picker affordance is what the owner
     sees, and a hand-drawn triangle only added a stray mark next to the icon
     (and rendered as a fallback box on phones without that glyph). */
  #interval-wrap { position: relative; display: flex; align-items: center; }
  /* an invisible native picker exactly over the button: a tap opens the
     system picker instead of the page inventing its own dropdown */
  #interval-select {
    position: absolute; inset: 0; opacity: 0; width: 100%; height: 100%;
    border: 0; margin: 0; cursor: pointer; font-size: 1rem;
  }

  /* -- wi-fi tab -- */
  #wifi-view { overflow-y: auto; padding: 0.75rem; gap: 0.75rem; }
  #wifi-configured:empty { display: none; }
  .wifi-section { color: #9a9a9a; font-size: 0.85rem; margin: 0.25rem 0; }
  /* a saved connection that is the one in use right now */
  .wifi-active { background: #1d2a1d; }
  .wifi-card { background: #161616; border-radius: 12px; padding: 0.85rem 1rem; }
  #wifi-current { font-size: 1.05rem; }
  #wifi-current .wifi-ip { color: #9a9a9a; font-size: 0.9rem; }
  .wifi-connected { color: #7fd18a; }
  .wifi-disconnected { color: #e0a05a; }
  .wifi-title { color: #9a9a9a; font-size: 0.85rem; text-transform: uppercase;
                letter-spacing: 0.04em; margin: 0.25rem 0.25rem 0; }
  .wifi-net {
    display: flex; align-items: center; gap: 0.6rem; background: #161616;
    border-radius: 10px; padding: 0.8rem 0.9rem; margin-top: 0.4rem; cursor: pointer;
  }
  .wifi-net:active { background: #242424; }
  .wifi-net .wifi-ssid { flex: 1 1 auto; }
  .wifi-net .wifi-signal { color: #9a9a9a; font-size: 0.9rem; }
  .wifi-empty { color: #9a9a9a; padding: 0.75rem 0.25rem; }
  #wifi-connect-form { background: #161616; border-radius: 12px; padding: 0.85rem 1rem; }
  #wifi-connect-form label {
    display: block; color: #9a9a9a; font-size: 0.9rem; margin-bottom: 0.35rem;
  }
  #wifi-password {
    width: 100%; padding: 0.7rem; font-size: 1rem; border-radius: 8px;
    border: 1px solid #333; background: #0c0c0c; color: #fff;
  }
  .wifi-form-buttons { display: flex; gap: 0.5rem; margin-top: 0.7rem; }
  .wifi-form-buttons button {
    flex: 1 1 0; padding: 0.7rem; font-size: 1rem; border: 0; border-radius: 8px; cursor: pointer;
  }
  #wifi-connect-btn { background: #4a9eff; color: #fff; }
  #wifi-cancel-btn { background: #2c2c2c; color: #fff; }
  #wifi-message { min-height: 1.2rem; padding: 0 0.25rem; font-size: 0.95rem; }
  .wifi-msg-ok { color: #7fd18a; }
  .wifi-msg-err { color: #e07a6a; }
  .wifi-msg-pending { color: #9a9a9a; }
  #wifi-rescan {
    flex: 0 0 auto; margin: 0.25rem; padding: 0.8rem; font-size: 1rem;
    background: #2c2c2c; color: #fff; border: 0; border-radius: 10px; cursor: pointer;
  }

  /* -- sources tab -- */
  #sources-view, #events-view { overflow-y: auto; padding: 0.75rem; gap: 0.5rem; }
  #sources-view .wifi-section { margin: 0.5rem 0.25rem 0.1rem; }
  .src-card {
    background: #161616; border-radius: 12px; padding: 0.8rem 1rem; margin-top: 0.4rem;
  }
  .src-name { font-size: 1.05rem; }
  .src-detail { color: #9a9a9a; font-size: 0.9rem; margin-top: 0.2rem; }
  /* a configured Drive folder links to its cloud folder; the link carries the
     folder's name and is the way out to Google Drive */
  .src-name a { color: #4a9eff; text-decoration: none; overflow-wrap: anywhere; }
  .src-name a:active { text-decoration: underline; }
  /* one row per event: the name and how much of the library it holds, with the
     whole row being the tap target that plays just this event */
  .evt-row {
    display: flex; align-items: center; gap: 0.6rem; background: #161616;
    border-radius: 10px; padding: 0.8rem 0.9rem; margin-top: 0.4rem; cursor: pointer;
  }
  .evt-row:active { background: #242424; }
  .evt-row.focused { background: #1d2a1d; }
  .evt-name { flex: 1 1 auto; overflow-wrap: anywhere; }
  /* the name and its source stack in one column so a long source list does not
     push the count and the hide toggle off a narrow phone screen */
  .evt-info { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; }
  .evt-info .evt-name { flex: 0 0 auto; }
  .evt-source { color: #9a9a9a; font-size: 0.75rem; overflow-wrap: anywhere; }
  .evt-count { color: #9a9a9a; font-size: 0.9rem; white-space: nowrap; }
  .evt-empty { color: #9a9a9a; padding: 0.75rem 0.25rem; }
  #sources-message { min-height: 1.2rem; padding: 0 0.25rem; font-size: 0.95rem; }
  #sources-play-all {
    flex: 0 0 auto; margin: 0.5rem 0.25rem 0.25rem; padding: 0.8rem; font-size: 1rem;
    background: #4a9eff; color: #fff; border: 0; border-radius: 10px; cursor: pointer;
  }
  #sources-play-all:disabled { background: #2c2c2c; color: #9a9a9a; }
  /* the hide toggle on an event row: the row itself plays the event, so a tap
     here must not do that as well */
  .evt-hide {
    flex: 0 0 auto; padding: 0.4rem 0.75rem; font-size: 0.9rem; background: #2c2c2c;
    color: #fff; border: 0; border-radius: 8px; cursor: pointer;
  }
  /* a hidden event stays listed -- dimmed, and only offered back */
  .evt-row.hidden { opacity: 0.45; }
  #sources-excluded .evt-name { font-size: 1rem; }
  /* the source rows: an indexed source, a configured folder or a share. The
     type icon sits on the left; a share added from the phone has to be
     removable from the phone, so every configured row carries its control. */
  #sources-list .src-card, #sources-configured .src-card {
    display: flex; align-items: center; gap: 0.6rem;
  }
  #sources-list .src-card > div, #sources-configured .src-card > div {
    flex: 1 1 auto; overflow-wrap: anywhere;
  }
  .src-icon { flex: 0 0 auto; display: inline-flex; }
  .src-icon svg { width: 1.25rem; height: 1.25rem; }
  .src-remove {
    flex: 0 0 auto; padding: 0.4rem 0.75rem; font-size: 0.9rem; background: #2c2c2c;
    color: #fff; border: 0; border-radius: 8px; cursor: pointer;
  }
  #sources-add-buttons { display: flex; gap: 0.5rem; margin: 0.5rem 0.25rem 0; }
  #sources-add-buttons button {
    flex: 1 1 0; padding: 0.7rem 0.5rem; font-size: 0.95rem; background: #2c2c2c;
    color: #fff; border: 0; border-radius: 10px; cursor: pointer;
  }
  /* the two add forms, styled like the Wi-Fi connect form */
  .src-form { background: #161616; border-radius: 12px; padding: 0.85rem 1rem; }
  .src-form label {
    display: block; color: #9a9a9a; font-size: 0.9rem; margin: 0.5rem 0 0.3rem;
  }
  .src-form label:first-child { margin-top: 0; }
  .src-form input {
    width: 100%; padding: 0.7rem; font-size: 1rem; border-radius: 8px;
    border: 1px solid #333; background: #0c0c0c; color: #fff;
  }
  .src-form-save { background: #4a9eff; color: #fff; }
  .src-form-cancel { background: #2c2c2c; color: #fff; }
  /* the sharing address inside the Drive add form: a docs line plus the
     address itself, selectable so it can be copied by hand (the LAN page is
     plain HTTP, where the clipboard API is unavailable) */
  .src-hint { color: #9a9a9a; font-size: 0.85rem; line-height: 1.45; }
  .src-hint .addr { color: #fff; user-select: all; word-break: break-all; }

  #toast {
    position: fixed; top: 12%; left: 50%; transform: translateX(-50%);
    background: rgba(0, 0, 0, 0.82); color: #fff; padding: 0.5rem 1rem;
    border-radius: 10px; font-size: 1rem; opacity: 0; transition: opacity 0.3s;
    pointer-events: none; white-space: nowrap; z-index: 5;
  }
  #toast.show { opacity: 1; }
</style>
</head>
<body>
  <!-- the tab order is the owner's: the library first (photos, then the
       events to narrow it), the plumbing (sources, Wi-Fi) last -->
  <div id="tabs">
    <button id="tab-photos" class="active">__PHOTOS__</button>
    <button id="tab-events">__EVENTS__</button>
    <button id="tab-sources">__SOURCES__</button>
    <button id="tab-wifi">__WIFI__</button>
  </div>

  <div id="photos-view" class="view active">
    <div id="stage">
      <img id="photo" alt="">
      <div id="notice">__NOTICE__</div>
    </div>
    <!-- single-event vs whole-library: two linked buttons acting as a pair of
         radio buttons; the frame's own focus decides which one is active -->
    <div id="play-mode-toggle">
      <button id="mode-all" class="mode-btn" aria-pressed="true">__MODE_ALL__</button>
      <button id="mode-event" class="mode-btn" aria-pressed="false" disabled>__MODE_EVENT__</button>
    </div>
    <!-- the focused event's name, or the whole-library text -->
    <div id="play-mode"></div>
    <div id="controls">
      <!-- first/last of the focused event: shown only while one event plays;
           they wear the bar icons the step buttons used to, and the steps
           themselves are the plain double arrows -->
      <!-- The icons are inline SVG, not Unicode glyphs: the media symbols
           (U+23EE/U+23EA/U+23E9/U+23E8/U+23F8/U+23F1 ...) are emoji by default,
           and a phone's emoji font paints them in colour -- orange on some --
           ignoring the CSS `color`, while the desktop's monochrome font
           happened to match. SVG drawn with `currentColor` is the button's own
           white on every browser. -->
      <button id="first" class="jump" aria-label="__FIRST__" title="__FIRST__">
        <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <rect x="4.6" y="5" width="2.6" height="14" rx="0.6"/>
          <polygon points="19.4,5.6 19.4,18.4 10,12"/>
        </svg>
      </button>
      <button id="prev" aria-label="__PREV__" title="__PREV__">
        <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <polygon points="11.2,5.6 11.2,18.4 3.4,12"/>
          <polygon points="20.6,5.6 20.6,18.4 12.8,12"/>
        </svg>
      </button>
      <button id="playpause" aria-label="__PAUSE__" title="__PAUSE__">
        <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <rect x="6.4" y="5" width="3.7" height="14" rx="0.8"/>
          <rect x="13.9" y="5" width="3.7" height="14" rx="0.8"/>
        </svg>
      </button>
      <button id="next" aria-label="__NEXT__" title="__NEXT__">
        <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <polygon points="3.4,5.6 3.4,18.4 11.2,12"/>
          <polygon points="12.8,5.6 12.8,18.4 20.6,12"/>
        </svg>
      </button>
      <button id="last" class="jump" aria-label="__LAST__" title="__LAST__">
        <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <polygon points="4.6,5.6 4.6,18.4 14,12"/>
          <rect x="16.8" y="5" width="2.6" height="14" rx="0.6"/>
        </svg>
      </button>
      <div id="interval-wrap">
        <button id="interval" aria-label="__INTERVAL__" title="__INTERVAL__">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
            <circle cx="12" cy="13.6" r="6.6" stroke-width="2.2"/>
            <path d="M12 9.8V13.6H15.2" stroke-width="2" stroke-linecap="round"
                  stroke-linejoin="round"/>
            <rect x="10.2" y="2.2" width="3.6" height="2.6" rx="0.7"
                  fill="currentColor" stroke="none"/>
            <path d="M12 4.8V7" stroke-width="1.8" stroke-linecap="round"/>
          </svg>
        </button>
        <select id="interval-select" aria-label="__INTERVAL__"></select>
      </div>
    </div>
  </div>

  <div id="wifi-view" class="view">
    <div class="wifi-card"><div id="wifi-current"></div></div>
    <!-- the frame's saved Wi-Fi connections, filled by renderConfigured() -->
    <div id="wifi-configured"></div>
    <div class="wifi-title">__AVAILABLE_NETWORKS__</div>
    <div id="wifi-networks"></div>
    <div id="wifi-connect-form" style="display: none;">
      <label id="wifi-connect-label" for="wifi-password"></label>
      <input id="wifi-password" type="password" placeholder="__PASSWORD__"
             autocomplete="off" autocapitalize="off">
      <div class="wifi-form-buttons">
        <button id="wifi-connect-btn">__CONNECT__</button>
        <button id="wifi-cancel-btn">__CANCEL__</button>
      </div>
    </div>
    <div id="wifi-message"></div>
    <button id="wifi-rescan">__RESCAN__</button>
    <!-- the deployed releases (the app and the fleet config), filled by
         renderVersions() from /api/state; hidden off a frame -->
    <div id="wifi-version" class="wifi-ip"></div>
  </div>

  <!-- what feeds the library, and the indexed structure: pick one event to see
       just its photos (the frame carries on with the rest when it runs out).
       No section captions: every source row wears a type icon on the left
       (folder / NAS share / Drive) that says what it is. The configured folders
       and shares are removable from here -- a share is installed by a root
       helper on the frame, so this tab is the only place the owner can add
       one; a plain local folder (say, on a USB disk) needs no helper at all. -->
  <div id="sources-view" class="view">
    <div id="sources-list"></div>
    <div id="sources-configured"></div>
    <div id="sources-add-buttons">
      <button id="sources-add-share">__ADD_SHARE__</button>
      <button id="sources-add-local">__ADD_LOCAL__</button>
      <button id="sources-add-drive">__ADD_DRIVE__</button>
    </div>
    <!-- The password goes in the POST body and never in a URL: a share
         description in a query string would end up in a log and in the browser
         history, and the helper reads the password on its stdin. -->
    <div id="share-form" class="src-form" style="display: none;">
      <label for="share-name">__SHARE_NAME__</label>
      <input id="share-name" type="text" autocomplete="off" autocapitalize="off">
      <label for="share-host">__SHARE_HOST__</label>
      <input id="share-host" type="text" autocomplete="off" autocapitalize="off">
      <label for="share-share">__SHARE_SHARE__</label>
      <input id="share-share" type="text" autocomplete="off" autocapitalize="off">
      <label for="share-user">__SHARE_USER__</label>
      <input id="share-user" type="text" autocomplete="off" autocapitalize="off">
      <label for="share-password">__SHARE_PASSWORD__</label>
      <input id="share-password" type="password" autocomplete="off" autocapitalize="off">
      <label for="share-mount">__SHARE_MOUNT__</label>
      <input id="share-mount" type="text" autocomplete="off" autocapitalize="off">
      <div class="wifi-form-buttons">
        <button id="share-save" class="src-form-save">__ADD_SHARE__</button>
        <button id="share-cancel" class="src-form-cancel">__CANCEL__</button>
      </div>
    </div>
    <div id="local-form" class="src-form" style="display: none;">
      <!-- a folder that already lives on the frame: nothing is installed, the
           engine just indexes it on its next sync -->
      <div class="src-hint">__LOCAL_HINT__</div>
      <label for="local-path">__LOCAL_PATH__</label>
      <input id="local-path" type="text" autocomplete="off" autocapitalize="off">
      <label for="local-name">__LOCAL_NAME__</label>
      <input id="local-name" type="text" autocomplete="off" autocapitalize="off">
      <div class="wifi-form-buttons">
        <button id="local-save" class="src-form-save">__ADD_LOCAL__</button>
        <button id="local-cancel" class="src-form-cancel">__CANCEL__</button>
      </div>
    </div>
    <div id="drive-form" class="src-form" style="display: none;">
      <!-- what has to happen before a folder can be added here: the owner shares
           the folder in Drive with the frame's service account, whose address
           the engine reports (null when the frame has no readable key) -->
      <div id="drive-account" class="src-hint"></div>
      <label for="drive-folder">__DRIVE_FOLDER__</label>
      <input id="drive-folder" type="text" autocomplete="off" autocapitalize="off">
      <div class="wifi-form-buttons">
        <button id="drive-save" class="src-form-save">__ADD_DRIVE__</button>
        <button id="drive-cancel" class="src-form-cancel">__CANCEL__</button>
      </div>
    </div>
  </div>

  <!-- the events derived from the folder structure: pick one to see just its
       photos (the frame carries on with the rest when it runs out). The order
       toggle sits at the top of the page, with "Play everything" under it so
       going back to the whole library is one tap away whenever a single event
       is playing. -->
  <div id="events-view" class="view">
    <!-- how the list below is ordered: by name, or newest event first -- the
         same linked pair of toggle buttons the photos tab uses -->
    <div id="events-sort-toggle">
      <button id="sort-name" class="mode-btn active" aria-pressed="true">__SORT_NAME__</button>
      <button id="sort-newest" class="mode-btn" aria-pressed="false">__SORT_NEWEST__</button>
    </div>
    <button id="sources-play-all">__PLAY_EVERYTHING__</button>
    <div class="wifi-title">__EVENTS__</div>
    <div id="sources-events"></div>
    <!-- what the owner has hidden: it stays hidden across a reboot, so it is
         listed on its own and can be shown again from here -->
    <div id="sources-excluded-section" style="display: none;">
      <div class="wifi-title">__HIDDEN_EVENTS__</div>
      <div id="sources-excluded"></div>
    </div>
    <div id="sources-message"></div>
  </div>

  <div id="toast"></div>
  <script>
    const I18N = __I18N__;
    const $ = (id) => document.getElementById(id);

    // ---- shared ----
    const toast = $("toast");
    let toastTimer = null;
    function showToast(text) {
      toast.textContent = text;
      toast.classList.add("show");
      if (toastTimer) clearTimeout(toastTimer);
      toastTimer = setTimeout(() => toast.classList.remove("show"), 1800);
    }
    async function post(path, body) {
      try {
        const r = await fetch(path, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body || {}),
        });
        return { ok: r.ok, data: await r.json() };
      } catch (e) { return { ok: false, data: null }; }
    }

    // A date the way the page shows it: the page's language, date only. The
    // index stores ISO date-times ("2005-06-05T17:23:00"); the owner wants
    // "5. 6. 2005", not a raw string with a time in it. Only the date part is
    // read -- as local calendar parts, so the phone's time zone can never
    // shift the day -- and a value that is not a date is shown as it is.
    const DATE_FORMAT = (() => {
      try {
        return new Intl.DateTimeFormat(document.documentElement.lang || undefined, {
          dateStyle: "medium",
        });
      } catch (e) { return null; }
    })();
    function formatDate(iso) {
      if (!iso) return "";
      const m = /^([0-9]{4})-([0-9]{2})-([0-9]{2})/.exec(iso);
      if (!m || !DATE_FORMAT) return iso;
      return DATE_FORMAT.format(new Date(+m[1], +m[2] - 1, +m[3]));
    }

    // ---- tabs ----
    function showTab(name) {
      for (const tab of ["photos", "events", "sources", "wifi"]) {
        $("tab-" + tab).classList.toggle("active", name === tab);
        $(tab + "-view").classList.toggle("active", name === tab);
      }
      if (name === "wifi") loadWifi();
      if (name === "sources" || name === "events") loadSources();
    }
    for (const tab of ["photos", "events", "sources", "wifi"]) {
      $("tab-" + tab).addEventListener("click", () => showTab(tab));
    }

    // ---- photos tab ----
    const photo = $("photo");
    const notice = $("notice");
    const stage = $("stage");
    const playpause = $("playpause");
    // The play/pause flag comes from the engine, never from here: a physical
    // button, the engine's scheduler and this page all move it, and the page
    // polls the engine's published state every few seconds.
    let paused = false;
    let photoVersion = null;

    function setPhoto(version) {
      photoVersion = version;
      photo.src = "/api/photo?t=" + encodeURIComponent(version);
      notice.style.display = "none";
      photo.style.display = "block";
    }
    function showNotice(text) {
      notice.textContent = text;
      notice.style.display = "flex";
      photo.style.display = "none";
    }
    // the play/pause icons are inline SVG, not Unicode, for the same reason as
    // the other control buttons: the media symbols are emoji by default and a
    // phone's emoji font paints them in colour, ignoring the CSS `color`.
    const PLAY_SVG =
      '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">' +
      '<polygon points="7.5,4.8 7.5,19.2 19.5,12"/></svg>';
    const PAUSE_SVG =
      '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">' +
      '<rect x="6.4" y="5" width="3.7" height="14" rx="0.8"/>' +
      '<rect x="13.9" y="5" width="3.7" height="14" rx="0.8"/></svg>';
    function setPlayIcon() {
      playpause.innerHTML = paused ? PLAY_SVG : PAUSE_SVG;
      const label = paused ? I18N.play : I18N.pause;
      playpause.setAttribute("aria-label", label);
      playpause.setAttribute("title", label);
    }
    // One action at a time, and the button says "working" until the page shows
    // the effect: the engine takes seconds to answer while it is converting
    // photos, and without this a tap reads as ignored. A second tap or swipe
    // during that wait is dropped rather than queued -- the frame is already
    // moving, and a queued second change would land on the wrong photo.
    let actionBusy = false;
    async function action(name, btn) {
      if (actionBusy) return;
      actionBusy = true;
      if (btn) btn.classList.add("busy");
      const beforeVersion = photoVersion;
      const beforePaused = paused;
      try {
        const r = await post("/api/action", { action: name });
        if (!r.ok) {
          showToast(I18N.connect_failed);
          return;
        }
        // the engine answered: keep the button "working" until the page shows
        // the effect -- the photo changed, or the pause flipped -- so the owner
        // sees the request carried through rather than guessing
        for (let i = 0; i < 24; i++) {
          await poll(true);
          const done =
            name === "hold" ? paused !== beforePaused : photoVersion !== beforeVersion;
          if (done) break;
          await new Promise((resolve) => setTimeout(resolve, 250));
        }
      } finally {
        actionBusy = false;
        if (btn) btn.classList.remove("busy");
      }
    }
    async function poll(force) {
      try {
        const r = await fetch("/api/state");
        const s = await r.json();
        if (typeof s.paused === "boolean" && s.paused !== paused) {
          paused = s.paused;
          setPlayIcon();
        }
        fillIntervalOptions(s.intervals || []);
        if (typeof s.interval === "number") intervalSelect.value = String(s.interval);
        if (s.event !== undefined) setCurrentEvent(s.event);
        if (s.focus !== undefined) setPlayMode(s.focus);
        renderVersions(s);
        if (force || s.photo_version !== photoVersion) {
          if (s.photo_version !== null && s.photo_version !== undefined) setPhoto(s.photo_version);
          else showNotice(I18N.no_photo);
        }
      } catch (e) { /* the frame is unreachable; keep showing the last photo */ }
    }

    $("prev").addEventListener("click", () => action("previous", $("prev")));
    $("next").addEventListener("click", () => action("next", $("next")));
    playpause.addEventListener("click", () => action("hold", playpause));

    // the linked toggle pair for the photo on screen. The ordering plugin
    // reports the event it drew in /api/state, so the page learns it by
    // polling; "Event" asks for that event, "Everything" clears the focus --
    // the same requests the Sources tab's buttons make.
    let currentEvent = null;
    function setCurrentEvent(event) {
      currentEvent = event && typeof event.event === "string" ? event : null;
      $("mode-event").disabled = !currentEvent;
    }
    // which side of the toggle is live, and the text row under it: the focused
    // event's name, or the whole-library text when nothing is focused. The
    // focus file is the ordering plugin's own input, so this follows the frame
    // rather than the last tap: a physical button or the engine's own
    // scheduler moving it shows up here too.
    function setPlayMode(focus) {
      $("mode-all").classList.toggle("active", !focus);
      $("mode-all").setAttribute("aria-pressed", focus ? "false" : "true");
      $("mode-event").classList.toggle("active", !!focus);
      $("mode-event").setAttribute("aria-pressed", focus ? "true" : "false");
      let label = I18N.playing_all;
      if (focus) {
        label = I18N.playing_event.replace("{event}", focus.label);
        // the drawn photo's place within the focused event ("3 / 24"), when the
        // frame reports it -- it does only while this very event is on screen,
        // so a stale library draw never lends its numbers to the event's name
        if (
          currentEvent &&
          currentEvent.event === focus.event &&
          typeof currentEvent.position === "number" &&
          typeof currentEvent.total === "number"
        ) {
          label += " \u00b7 " + currentEvent.position + " / " + currentEvent.total;
        }
      }
      $("play-mode").textContent = label;
      // the first/last jump buttons only make sense inside one event
      $("first").classList.toggle("shown", !!focus);
      $("last").classList.toggle("shown", !!focus);
    }
    // jump to an end of the focused event; the same one-shot request the held
    // TPhat keys make, so the frame answers whichever control was used
    async function jumpTo(kind) {
      const btn = $(kind);
      btn.classList.add("busy");
      try {
        const r = await post("/api/nav", { kind });
        if (r.ok) await poll(true);
        else showToast(I18N.connect_failed);
      } finally {
        btn.classList.remove("busy");
      }
    }
    $("first").addEventListener("click", () => jumpTo("first"));
    $("last").addEventListener("click", () => jumpTo("last"));
    // back to the whole library: an empty ``event`` is the clear-focus request
    async function stopEvent() {
      const r = await post("/api/sources/play", {});
      if (r.ok) {
        showToast(I18N.playing_all);
        await poll(true);
      } else {
        showToast(I18N.connect_failed);
      }
    }
    $("mode-all").addEventListener("click", () => stopEvent());
    $("mode-event").addEventListener("click", async () => {
      if (!currentEvent) return;
      const btn = $("mode-event");
      btn.classList.add("busy");
      try {
        const r = await post("/api/sources/play", { event: currentEvent.event });
        if (r.ok) {
          showToast(I18N.playing_event.replace("{event}", currentEvent.label));
        } else {
          showToast(I18N.connect_failed);
        }
      } finally {
        btn.classList.remove("busy");
      }
    });

    // the interval dropdown: its options are filled from the engine, so the
    // steps live in one place (DELAY_STEPS in engine.py) rather than in the
    // page as well; the invisible <select> keeps the native picker on a phone.
    const intervalSelect = $("interval-select");
    function fillIntervalOptions(intervals) {
      if (!intervals.length || intervalSelect.options.length === intervals.length) return;
      intervalSelect.innerHTML = "";
      for (const item of intervals) {
        const option = document.createElement("option");
        option.value = String(item.seconds);
        option.textContent = item.label;
        intervalSelect.appendChild(option);
      }
    }
    intervalSelect.addEventListener("change", async () => {
      const seconds = Number(intervalSelect.value);
      const r = await post("/api/interval", { interval: seconds });
      if (r.ok && r.data && r.data.label)
        showToast(I18N.interval_set.replace("{value}", r.data.label));
      await poll(true);
    });

    // swipe left/right on the photo to move between photos
    let touchX = null;
    stage.addEventListener(
      "touchstart", (e) => { touchX = e.changedTouches[0].clientX; }, { passive: true }
    );
    stage.addEventListener(
      "touchend", (e) => {
        if (touchX === null) return;
        const dx = e.changedTouches[0].clientX - touchX;
        touchX = null;
        if (Math.abs(dx) < 50) return;
        action(dx < 0 ? "next" : "previous");   // swipe left = next
      }, { passive: true }
    );

    // ---- wi-fi tab ----
    let selectedSsid = null;
    let selectedSecured = false;
    // the scanned network's SECURITY field: it decides the key management the
    // profile gets, so an open network is not written as a PSK one
    let selectedSecurity = "";

    // the deployed releases (the app and the fleet config) at the bottom of
    // the tab; hidden when neither is known (a dev machine off a frame)
    function renderVersions(s) {
      const el = $("wifi-version");
      const parts = [];
      if (s.app_version) parts.push(I18N.app_version + " " + s.app_version);
      if (s.fleet_version) parts.push(I18N.fleet_version + " " + s.fleet_version);
      el.textContent = parts.join(" · ");
      el.style.display = parts.length ? "block" : "none";
    }

    function renderWifiStatus(status) {
      const el = $("wifi-current");
      el.innerHTML = "";
      if (status.connected) {
        const line = document.createElement("div");
        line.className = "wifi-connected";
        line.textContent = I18N.connected_to.replace("{ssid}", status.ssid || "");
        el.appendChild(line);
        if (status.ip) {
          const ip = document.createElement("div");
          ip.className = "wifi-ip";
          ip.textContent = I18N.ip_address + ": " + status.ip;
          el.appendChild(ip);
        }
      } else {
        const line = document.createElement("div");
        line.className = "wifi-disconnected";
        line.textContent = I18N.not_connected;
        el.appendChild(line);
      }
    }

    function renderNetworks(networks) {
      const box = $("wifi-networks");
      box.innerHTML = "";
      if (!networks || networks.length === 0) {
        const empty = document.createElement("div");
        empty.className = "wifi-empty";
        empty.textContent = I18N.no_networks;
        box.appendChild(empty);
        return;
      }
      for (const net of networks) {
        const secured = !!(net.security && net.security.length);
        const row = document.createElement("div");
        row.className = "wifi-net";
        const ssid = document.createElement("span");
        ssid.className = "wifi-ssid";
        ssid.textContent = net.ssid + (secured ? "  🔒" : "");
        const signal = document.createElement("span");
        signal.className = "wifi-signal";
        signal.textContent = net.signal + "%";
        row.appendChild(ssid);
        row.appendChild(signal);
        row.addEventListener("click", () =>
          selectNetwork(net.ssid, secured, net.security || "")
        );
        box.appendChild(row);
      }
    }

    // The frame's saved Wi-Fi connections, connected ones first: what the owner
    // configured, not what is in range (the list below that).
    function renderConfigured(connections) {
      const box = $("wifi-configured");
      if (!box) return;
      box.innerHTML = "";
      if (!connections || connections.length === 0) return;
      const title = document.createElement("div");
      title.className = "wifi-section";
      title.textContent = I18N.configured_networks;
      box.appendChild(title);
      for (const conn of connections) {
        const row = document.createElement("div");
        row.className = "wifi-net" + (conn.active ? " wifi-active" : "");
        const name = document.createElement("span");
        name.className = "wifi-ssid";
        name.textContent = conn.name;
        row.appendChild(name);
        if (conn.active) {
          const mark = document.createElement("span");
          mark.className = "wifi-signal";
          mark.textContent = "✓";
          row.appendChild(mark);
        }
        box.appendChild(row);
      }
    }

    function selectNetwork(ssid, secured, security) {
      selectedSsid = ssid;
      selectedSecured = secured;
      selectedSecurity = security || "";
      $("wifi-connect-label").textContent = ssid;
      const pw = $("wifi-password");
      pw.value = "";
      pw.style.display = secured ? "block" : "none";
      $("wifi-connect-form").style.display = "block";
      setMessage("", "");
      if (secured) pw.focus();
    }

    function setMessage(text, cls) {
      const el = $("wifi-message");
      el.textContent = text;
      el.className = cls;
    }

    // ``rescan`` asks the frame's radio for a fresh scan; without it the frame
    // returns NetworkManager's cached list, which is why the button used to
    // appear to do nothing.
    async function loadWifi(rescan) {
      $("wifi-networks").innerHTML =
        '<div class="wifi-empty">' + I18N.scanning + "</div>";
      try {
        const r = await fetch(rescan ? "/api/wifi?rescan=1" : "/api/wifi");
        const data = await r.json();
        renderWifiStatus(data.status || {});
        renderConfigured(data.configured || []);
        renderNetworks(data.networks || []);
      } catch (e) {
        $("wifi-networks").innerHTML =
          '<div class="wifi-empty">' + I18N.connect_failed + "</div>";
      }
    }

    async function doConnect() {
      const password = selectedSecured ? $("wifi-password").value : "";
      setMessage(I18N.connecting, "wifi-msg-pending");
      const r = await post("/api/wifi/connect", {
        ssid: selectedSsid,
        password: password,
        security: selectedSecurity,
      });
      if (r.ok) {
        setMessage(I18N.connected_ok, "wifi-msg-ok");
        $("wifi-connect-form").style.display = "none";
        setTimeout(() => loadWifi(false), 1500);   // refresh once it settles
      } else {
        setMessage((r.data && r.data.error) || I18N.connect_failed, "wifi-msg-err");
      }
    }

    $("wifi-connect-btn").addEventListener("click", doConnect);
    $("wifi-cancel-btn").addEventListener("click", () => {
      $("wifi-connect-form").style.display = "none";
    });
    $("wifi-password").addEventListener("keydown", (e) => {
      if (e.key === "Enter") doConnect();
    });
    // the click event object is not a rescan flag -- wrap it explicitly
    $("wifi-rescan").addEventListener("click", () => loadWifi(true));

    // ---- sources tab ----
    // The frame's sources and the events derived from the folder structure, read
    // from the engine's index. Tapping an event asks the frame to show just it;
    // the frame carries on with the whole library when that event runs out, so
    // this is a visit rather than a setting (and the focus itself lives in tmpfs,
    // so it costs the SD card nothing and a reboot clears it).
    function setSourcesMessage(text, cls) {
      const el = $("sources-message");
      el.textContent = text;
      el.className = cls;
    }

    // The type icon on the left of every source row: a folder for a local
    // source, a server for a NAS share, the Drive mark for Google Drive.
    // Embedded so the page stays one self-contained file (the server serves no
    // static files): the folder and server marks are Tabler Icons (MIT,
    // tabler.io), the Drive mark is Simple Icons (CC0, simpleicons.org).
    const SOURCE_ICONS = {
      local:
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"' +
        ' fill="none" stroke="currentColor" stroke-width="2"' +
        ' stroke-linecap="round" stroke-linejoin="round">' +
        '<path d="M5 4h4l3 3h7a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-14' +
        'a2 2 0 0 1 -2 -2v-11a2 2 0 0 1 2 -2"/></svg>',
      samba:
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"' +
        ' fill="none" stroke="currentColor" stroke-width="2"' +
        ' stroke-linecap="round" stroke-linejoin="round">' +
        '<path d="M3 7a3 3 0 0 1 3 -3h12a3 3 0 0 1 3 3v2a3 3 0 0 1 -3 3h-12' +
        'a3 3 0 0 1 -3 -3v-2"/>' +
        '<path d="M3 15a3 3 0 0 1 3 -3h12a3 3 0 0 1 3 3v2a3 3 0 0 1 -3 3h-12' +
        'a3 3 0 0 1 -3 -3l0 -2"/><path d="M7 8l0 .01"/>' +
        '<path d="M7 16l0 .01"/></svg>',
      drive:
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"' +
        ' fill="currentColor"><path d="M12.01 1.485c-2.082 0-3.754.02-3.743.047' +
        '.01.02 1.708 3.001 3.774 6.62l3.76 6.574h3.76c2.081 0 3.753-.02' +
        ' 3.742-.047-.005-.02-1.708-3.001-3.775-6.62l-3.76-6.574zm-4.76 1.73' +
        'a789.828 789.861 0 0 0-3.63 6.319L0 15.868l1.89 3.298 1.885 3.297' +
        ' 3.62-6.335 3.618-6.33-1.88-3.287C8.1 4.704 7.255 3.22 7.25 3.214' +
        'zm2.259 12.653-.203.348c-.114.198-.96 1.672-1.88 3.287a423.93 423.948' +
        ' 0 0 1-1.698 2.97c-.01.026 3.24.042 7.222.042h7.244l1.796-3.157' +
        'c.992-1.734 1.85-3.23 1.906-3.323l.104-.167h-7.249z"/></svg>',
    };

    function sourceIcon(kind) {
      const span = document.createElement("span");
      span.className = "src-icon";
      span.setAttribute("aria-hidden", "true");
      span.innerHTML = SOURCE_ICONS[kind] || SOURCE_ICONS.local;
      return span;
    }

    // The type of an indexed source row. The server now says which kind each
    // row is (``kind``), because a plain local folder and an SMB share look
    // alike by name alone; the name-based guess below is only the fallback for
    // a payload without it (an older server, a cached page).
    function sourceKind(source) {
      if (source.kind) return source.kind;
      const name = source.name;
      if (name === "Drive") return "drive";
      return name === "Local" ? "local" : "samba";
    }

    // ``driveFolded``: the configured Drive folders carry the Drive entry (see
    // renderConfiguredSources), so an index that only holds Drive photos leaves
    // this list empty -- and "nothing indexed yet" would then be a lie.
    function renderSourceList(sources, driveFolded) {
      const box = $("sources-list");
      box.innerHTML = "";
      if ((!sources || sources.length === 0) && !driveFolded) {
        const empty = document.createElement("div");
        empty.className = "evt-empty";
        empty.textContent = I18N.no_sources;
        box.appendChild(empty);
        return;
      }
      for (const source of sources) {
        const card = document.createElement("div");
        card.className = "src-card";
        card.appendChild(sourceIcon(sourceKind(source)));
        const info = document.createElement("div");
        const name = document.createElement("div");
        name.className = "src-name";
        name.textContent = source.name;
        info.appendChild(name);
        const detail = document.createElement("div");
        detail.className = "src-detail";
        detail.textContent = I18N.source_count.replace(
          "{count}", String(source.count)
        );
        if (source.oldest) {
          detail.textContent +=
            " · " +
            I18N.source_range
              .replace("{oldest}", formatDate(source.oldest))
              .replace("{newest}", formatDate(source.newest || ""));
        }
        info.appendChild(detail);
        card.appendChild(info);
        box.appendChild(card);
      }
    }

    // The order of the events list: by name -- the index's own order -- or
    // newest first, the event whose most recent photo is newest on top. It is
    // the owner's choice for the session; a reload starts at "by name". The
    // newest date is an ISO string, so a plain string compare orders the
    // events, and an event without a date sinks to the bottom.
    let eventsSort = "name";
    let sourcesData = null;

    function orderEvents(events) {
      if (eventsSort !== "newest") return events;
      return [...events].sort((a, b) => (b.newest || "").localeCompare(a.newest || ""));
    }

    function setEventsSort(mode) {
      eventsSort = mode;
      $("sort-name").classList.toggle("active", mode === "name");
      $("sort-name").setAttribute("aria-pressed", String(mode === "name"));
      $("sort-newest").classList.toggle("active", mode === "newest");
      $("sort-newest").setAttribute("aria-pressed", String(mode === "newest"));
      // reorder what is already on screen; the list needs no refetch
      if (sourcesData)
        renderEvents(
          sourcesData.events || [],
          sourcesData.focus || null,
          sourcesData.excluded || []
        );
    }

    $("sort-name").addEventListener("click", () => setEventsSort("name"));
    $("sort-newest").addEventListener("click", () => setEventsSort("newest"));

    function renderEvents(events, focus, excluded) {
      const box = $("sources-events");
      box.innerHTML = "";
      const focused = focus ? focus.event : null;
      const hidden = new Set((excluded || []).map((event) => event.name));
      const list = orderEvents(events || []);
      if (list.length === 0) {
        const empty = document.createElement("div");
        empty.className = "evt-empty";
        empty.textContent = I18N.no_sources;
        box.appendChild(empty);
        return;
      }
      for (const event of list) {
        const isHidden = hidden.has(event.name);
        const row = document.createElement("div");
        row.className =
          "evt-row" +
          (event.name === focused && !isHidden ? " focused" : "") +
          (isHidden ? " hidden" : "");
        const info = document.createElement("div");
        info.className = "evt-info";
        const name = document.createElement("span");
        name.className = "evt-name";
        // the empty name is a real event -- the photos whose folder gives no
        // event -- so it gets a readable label but is sent back as ""
        name.textContent = event.name ? event.name : I18N.unnamed_event;
        info.appendChild(name);
        // which collection the event's photos come from, as a shorthand (an
        // event can span sources when the same name exists in more than one)
        if (event.sources) {
          const source = document.createElement("span");
          source.className = "evt-source";
          source.textContent = event.sources.replace(/,/g, ", ");
          info.appendChild(source);
        }
        const count = document.createElement("span");
        count.className = "evt-count";
        count.textContent = I18N.event_photos.replace("{count}", String(event.count));
        row.appendChild(info);
        row.appendChild(count);
        row.appendChild(hideToggle(event.name, isHidden));
        // a hidden event is not offered to be played: the row's own tap target
        // is the play gesture, and hiding it was the point
        if (!isHidden) row.addEventListener("click", () => playEvent(event.name));
        box.appendChild(row);
      }
    }

    // the per-row hide/show toggle. The row is a tap target that plays the
    // event, so the tap here must not reach it.
    function hideToggle(event, isHidden) {
      const toggle = document.createElement("button");
      toggle.className = "evt-hide";
      toggle.textContent = isHidden ? I18N.show_event : I18N.hide_event;
      toggle.addEventListener("click", (e) => {
        e.stopPropagation();
        if (isHidden) showEventAgain(event);
        else hideEvent(event);
      });
      return toggle;
    }

    // what the owner has hidden: it lasts across a reboot, so it is listed apart
    // from the events the frame would otherwise show
    function renderExcluded(excluded) {
      const box = $("sources-excluded");
      box.innerHTML = "";
      const list = excluded || [];
      for (const event of list) {
        const row = document.createElement("div");
        row.className = "evt-row hidden";
        const name = document.createElement("span");
        name.className = "evt-name";
        name.textContent = event.name ? event.name : I18N.unnamed_event;
        row.appendChild(name);
        row.appendChild(hideToggle(event.name, true));
        box.appendChild(row);
      }
      $("sources-excluded-section").style.display = list.length ? "block" : "none";
    }

    // Hiding and showing write to the SD card, so they can fail: the frame says
    // so rather than leaving the owner believing the event is hidden.
    async function hideEvent(event) {
      const r = await post("/api/sources/hide", { event: event });
      if (r.ok) {
        showToast(I18N.hidden_event.replace("{event}", event || I18N.unnamed_event));
        await loadSources();
      } else {
        setSourcesMessage((r.data && r.data.error) || I18N.save_failed, "wifi-msg-err");
      }
    }

    async function showEventAgain(event) {
      const r = await post("/api/sources/show", { event: event });
      if (r.ok) {
        showToast(I18N.showing_again.replace("{event}", event || I18N.unnamed_event));
        await loadSources();
      } else {
        setSourcesMessage((r.data && r.data.error) || I18N.save_failed, "wifi-msg-err");
      }
    }

    // ---- what feeds the library ----
    // The extra folders and shares the engine indexes, and the three forms that
    // add one. A NAS share is installed by a root helper on the frame, so this
    // tab is the only place the owner can bring one -- and take it back; a plain
    // local folder (say, on a USB disk) needs no helper, only a path. Every
    // change here runs on the frame, so it answers with a message the owner can
    // act on, and the lists are read back from the frame rather than guessed
    // here.
    //
    // Its own name on purpose: the Wi-Fi tab has a ``renderConfigured`` too, and
    // two declarations of one name in a single script silently shadow each other
    // -- the last one wins, so the Wi-Fi list would have been drawn by this
    // function instead. ``test_no_js_function_is_declared_twice`` pins that.
    // ``drive`` is the index's Drive entry (count and date range), handed over
    // by the server because the Drive source card itself is folded into the
    // folder rows: one Drive entry on screen, not one per layer.
    function renderConfiguredSources(shares, localFolders, folders, drive) {
      const box = $("sources-configured");
      box.innerHTML = "";
      const list = shares || [];
      const plainFolders = localFolders || [];
      const driveFolders = folders || [];
      if (list.length === 0 && plainFolders.length === 0 && driveFolders.length === 0) {
        const empty = document.createElement("div");
        empty.className = "evt-empty";
        empty.textContent = I18N.no_extra_sources;
        box.appendChild(empty);
        return;
      }
      for (const share of list) box.appendChild(shareCard(share));
      for (const row of plainFolders) box.appendChild(localFolderCard(row));
      // several folders: a photo's recorded path is relative to its own root,
      // so the index cannot tell which folder a photo came from -- the source's
      // totals travel on a plain line of their own, not on a caption
      if (driveFolders.length > 1 && drive) {
        const totalsLine = document.createElement("div");
        totalsLine.className = "wifi-section";
        totalsLine.textContent = driveTotals(drive);
        box.appendChild(totalsLine);
      }
      // a single folder is the whole source: its card carries the count and
      // the date range too, so nothing is left on a separate Drive row
      const totals = driveFolders.length === 1 ? drive : null;
      for (const folder of driveFolders) box.appendChild(folderCard(folder, totals));
    }

    // "1425 photos · 5. 5. 2018 – 28. 12. 2026" (localized, date only) -- the
    // source card's detail line
    function driveTotals(source) {
      let text = I18N.source_count.replace("{count}", String(source.count));
      if (source.oldest)
        text +=
          " · " +
          I18N.source_range
            .replace("{oldest}", formatDate(source.oldest))
            .replace("{newest}", formatDate(source.newest || ""));
      return text;
    }

    // The docs snippet of the add-folder form: a folder only shows up once it
    // is shared in Drive with the frame's own service account, so the form
    // names that address. The page is plain HTTP on the LAN, where the
    // clipboard API is unavailable -- the address is selectable (user-select:
    // all), so a long press copies it by hand.
    function renderDriveAccount(email) {
      const el = $("drive-account");
      el.innerHTML = "";
      if (!email) {
        el.textContent = I18N.drive_no_account;
        return;
      }
      const line = document.createElement("div");
      line.appendChild(document.createTextNode(I18N.drive_share_with + " "));
      const addr = document.createElement("span");
      addr.className = "addr";
      addr.textContent = email;
      line.appendChild(addr);
      el.appendChild(line);
    }

    function shareCard(share) {
      const card = document.createElement("div");
      card.className = "src-card";
      card.appendChild(sourceIcon("samba"));
      const info = document.createElement("div");
      const name = document.createElement("div");
      name.className = "src-name";
      name.textContent = share.name;
      const detail = document.createElement("div");
      detail.className = "src-detail";
      // a NAS that is down is what the owner wants to see here: the share stays
      // listed and the engine reports its folder as unavailable
      detail.textContent =
        share.mount_point +
        " · " +
        (share.mounted ? I18N.share_mounted : I18N.share_not_mounted);
      info.appendChild(name);
      info.appendChild(detail);
      card.appendChild(info);
      card.appendChild(
        removeButton(
          () => removeShare(share),
          I18N.confirm_remove_share.replace("{name}", share.name)
        )
      );
      return card;
    }

    // A plain local folder -- one that already lives on the frame, indexed on
    // its own merits. Nothing was installed, so nothing is uninstalled: the
    // trash bin only stops the indexing (the files stay where they are).
    function localFolderCard(row) {
      const card = document.createElement("div");
      card.className = "src-card";
      card.appendChild(sourceIcon("local"));
      const info = document.createElement("div");
      const name = document.createElement("div");
      name.className = "src-name";
      name.textContent = row.name;
      const detail = document.createElement("div");
      detail.className = "src-detail";
      // a folder on a disk that is not plugged in is what the owner wants to
      // see here: the entry stays listed and says the folder is missing
      detail.textContent =
        row.path + " · " + (row.exists ? I18N.folder_present : I18N.folder_missing);
      info.appendChild(name);
      info.appendChild(detail);
      card.appendChild(info);
      card.appendChild(
        removeButton(
          () => removeLocalFolder(row),
          I18N.confirm_remove_local.replace("{name}", row.name)
        )
      );
      return card;
    }

    function folderCard(row, totals) {
      const card = document.createElement("div");
      card.className = "src-card";
      card.appendChild(sourceIcon("drive"));
      const info = document.createElement("div");
      const name = document.createElement("div");
      name.className = "src-name";
      // a folder is known by the id or by the link the owner pasted; when the
      // frame has a cloud link for it, the name leads there
      const label = row.name || row.folder;
      if (row.link) {
        const link = document.createElement("a");
        link.href = row.link;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = label;
        name.appendChild(link);
      } else {
        name.textContent = label;
      }
      info.appendChild(name);
      // who the folder belongs to, on the same line as the name; the count and
      // date range stay on their own line when this is the only configured
      // folder and so carries the whole source's totals
      const owner = row.owner_name || row.owner_email;
      if (owner) name.appendChild(document.createTextNode(" · " + owner));
      if (totals) {
        const detail = document.createElement("div");
        detail.className = "src-detail";
        detail.textContent = driveTotals(totals);
        info.appendChild(detail);
      }
      card.appendChild(info);
      card.appendChild(
        removeButton(
          () => removeFolder(row.folder),
          I18N.confirm_remove_folder.replace("{folder}", label)
        )
      );
      return card;
    }

    // the trash bin on a defined source: removing one is destructive (it
    // unmounts a share or drops a folder), so it asks before doing it
    function removeButton(onRemove, confirmText) {
      const button = document.createElement("button");
      button.className = "src-remove";
      button.textContent = "🗑";
      button.setAttribute("aria-label", I18N.remove_source);
      button.setAttribute("title", I18N.remove_source);
      button.addEventListener("click", () => {
        if (window.confirm(confirmText)) onRemove();
      });
      return button;
    }

    // One report for all four changes: a refusal carries the frame's own reason
    // (a value ShareConfig refuses, a folder the engine will not take), and a
    // warning means the change happened but something is left over.
    async function reportChange(answer, toast) {
      const data = (answer && answer.data) || {};
      if (!answer || !answer.ok) {
        setSourcesMessage(data.error || I18N.save_failed, "wifi-msg-err");
        return;
      }
      showToast(toast);
      // the list is not on the state poll, so reloading it here is what the
      // owner sees change; it costs one read of the index and of the config
      await loadSources();
      // a warning is the frame's own leftover (a share that is gone but still
      // listed), and it is set after the reload, which reports the focus instead
      if (data.warning) setSourcesMessage(data.warning, "wifi-msg-err");
    }

    async function removeShare(share) {
      setSourcesMessage(I18N.working, "wifi-msg-pending");
      const r = await post("/api/sources/smb/remove", { mount_point: share.mount_point });
      await reportChange(r, I18N.share_removed.replace("{name}", share.name));
    }

    async function removeLocalFolder(row) {
      const r = await post("/api/sources/local/remove", { path: row.path });
      await reportChange(r, I18N.folder_removed.replace("{folder}", row.name));
    }

    async function removeFolder(folder) {
      const r = await post("/api/sources/drive/remove", { folder: folder });
      const data = (r && r.data) || {};
      if (r.ok && Array.isArray(data.folders) && data.folders.length === 0) {
        // the last one: Google Drive is switched off with it, which the owner
        // must hear -- otherwise the photos simply stop arriving
        await reportChange(r, I18N.drive_switched_off);
      } else {
        await reportChange(r, I18N.folder_removed.replace("{folder}", folder));
      }
    }

    async function addShare() {
      setSourcesMessage(I18N.working, "wifi-msg-pending");
      const name = $("share-name").value.trim();
      const r = await post("/api/sources/smb", {
        name: name,
        host: $("share-host").value.trim(),
        share: $("share-share").value.trim(),
        user: $("share-user").value.trim(),
        mount_point: $("share-mount").value.trim(),
        password: $("share-password").value,
      });
      // the password is cleared either way: a form that keeps it after a failed
      // attempt is one keystroke away from sending the wrong one again
      $("share-password").value = "";
      const data = (r && r.data) || {};
      if (r.ok) $("share-form").style.display = "none";
      await reportChange(r, I18N.share_added.replace("{name}", data.name || name));
    }

    async function addLocalFolder() {
      setSourcesMessage(I18N.working, "wifi-msg-pending");
      const path = $("local-path").value.trim();
      const r = await post("/api/sources/local", {
        path: path,
        name: $("local-name").value.trim(),
      });
      const data = (r && r.data) || {};
      if (r.ok) {
        $("local-path").value = "";
        $("local-name").value = "";
        $("local-form").style.display = "none";
      }
      await reportChange(r, I18N.folder_added.replace("{folder}", data.name || path));
    }

    async function addDriveFolder() {
      const folder = $("drive-folder").value.trim();
      const r = await post("/api/sources/drive", { folder: folder });
      if (r.ok) {
        $("drive-folder").value = "";
        $("drive-form").style.display = "none";
      }
      await reportChange(r, I18N.folder_added.replace("{folder}", folder));
    }

    // One form at a time: two open forms on a phone screen are two "add" buttons
    // and no way to tell which one a tap fills.
    function showSourceForm(id, show) {
      for (const form of ["share-form", "local-form", "drive-form"])
        $(form).style.display = show && id === form ? "block" : "none";
    }

    $("sources-add-share").addEventListener("click", () => showSourceForm("share-form", true));
    $("share-cancel").addEventListener("click", () => showSourceForm("share-form", false));
    $("share-save").addEventListener("click", () => addShare());
    $("sources-add-local").addEventListener("click", () => showSourceForm("local-form", true));
    $("local-cancel").addEventListener("click", () => showSourceForm("local-form", false));
    $("local-save").addEventListener("click", () => addLocalFolder());
    $("sources-add-drive").addEventListener("click", () => showSourceForm("drive-form", true));
    $("drive-cancel").addEventListener("click", () => showSourceForm("drive-form", false));
    $("drive-save").addEventListener("click", () => addDriveFolder());
    // Enter submits, the way the Wi-Fi form does: it is the phone keyboard's own
    // key, and the password is the last field of a share form
    $("share-password").addEventListener("keydown", (e) => {
      if (e.key === "Enter") addShare();
    });
    $("local-path").addEventListener("keydown", (e) => {
      if (e.key === "Enter") addLocalFolder();
    });
    $("drive-folder").addEventListener("keydown", (e) => {
      if (e.key === "Enter") addDriveFolder();
    });

    async function loadSources() {
      try {
        const r = await fetch("/api/sources");
        const data = await r.json();
        sourcesData = data;
        renderSourceList(data.sources || [], Boolean((data.drive_folders || []).length));
        renderEvents(data.events || [], data.focus || null, data.excluded || []);
        renderExcluded(data.excluded || []);
        renderConfiguredSources(
          data.shares || [],
          data.local_folders || [],
          data.drive_folders || [],
          data.drive_source || null
        );
        renderDriveAccount(data.drive_account || null);
        setPlayAllEnabled(Boolean(data.focus));
        if (data.error) setSourcesMessage(data.error, "wifi-msg-err");
        else if (data.focus)
          setSourcesMessage(
            I18N.playing_event.replace("{event}", data.focus.label),
            "wifi-msg-ok"
          );
        else setSourcesMessage(I18N.playing_all, "");
      } catch (e) {
        setSourcesMessage(I18N.connect_failed, "wifi-msg-err");
      }
    }

    function setPlayAllEnabled(enabled) {
      $("sources-play-all").disabled = !enabled;
    }

    async function playEvent(event) {
      const r = await post("/api/sources/play", { event: event });
      if (r.ok) {
        showToast(I18N.playing_event.replace("{event}", event || I18N.unnamed_event));
        await loadSources();
      } else {
        setSourcesMessage((r.data && r.data.error) || I18N.connect_failed, "wifi-msg-err");
      }
    }

    $("sources-play-all").addEventListener("click", async () => {
      const r = await post("/api/sources/play", {});
      if (r.ok) {
        showToast(I18N.playing_all);
        await loadSources();
      }
    });

    // ---- start ----
    setPlayIcon();
    poll(true);
    // The background poll tracks the switches the frame makes on its own -- the
    // slide interval landing, a physical button -- which the action loop above
    // does not cover. A photo change rewrites the shown file, so one poll is a
    // few cheap local reads (the slide interval is cached for 15 s and the pause
    // flag, the drawn event and the focus are tmpfs files), which keeps a
    // one-second cadence affordable and cuts the lag behind the panel.
    setInterval(poll, 1000);
  </script>
</body>
</html>
"""


def render_page(language: str = LANGUAGE) -> str:
    """The web UI page with every string translated into ``language``."""
    i18n = {
        "previous": t("previous", language),
        "next": t("next", language),
        "play": t("play", language),
        "pause": t("pause", language),
        "interval": t("interval", language),
        "interval_set": t("interval_set", language),
        "no_photo": t("no_photo", language),
        "connected_to": t("connected_to", language),
        "not_connected": t("not_connected", language),
        "ip_address": t("ip_address", language),
        "configured_networks": t("configured_networks", language),
        "scanning": t("scanning", language),
        "no_networks": t("no_networks", language),
        "connecting": t("connecting", language),
        "connected_ok": t("connected_ok", language),
        "connect_failed": t("connect_failed", language),
        "app_version": t("app_version", language),
        "fleet_version": t("fleet_version", language),
        "source_count": t("source_count", language),
        "source_range": t("source_range", language),
        "no_sources": t("no_sources", language),
        "playing_event": t("playing_event", language),
        "playing_all": t("playing_all", language),
        "drive_share_with": t("drive_share_with", language),
        "drive_no_account": t("drive_no_account", language),
        "unnamed_event": t("unnamed_event", language),
        "event_photos": t("event_photos", language),
        "hide_event": t("hide_event", language),
        "show_event": t("show_event", language),
        "hidden_events": t("hidden_events", language),
        "hidden_event": t("hidden_event", language),
        "showing_again": t("showing_again", language),
        "save_failed": t("save_failed", language),
        "no_extra_sources": t("no_extra_sources", language),
        "remove_source": t("remove_source", language),
        "confirm_remove_share": t("confirm_remove_share", language),
        "confirm_remove_folder": t("confirm_remove_folder", language),
        "confirm_remove_local": t("confirm_remove_local", language),
        "folder_present": t("folder_present", language),
        "folder_missing": t("folder_missing", language),
        "share_mounted": t("share_mounted", language),
        "share_not_mounted": t("share_not_mounted", language),
        "working": t("working", language),
        "share_added": t("share_added", language),
        "share_removed": t("share_removed", language),
        "folder_added": t("folder_added", language),
        "folder_removed": t("folder_removed", language),
        "drive_switched_off": t("drive_switched_off", language),
    }
    return (
        _TEMPLATE.replace("__LANG__", language)
        .replace("__TITLE__", t("title", language))
        .replace("__PHOTOS__", t("photos", language))
        .replace("__WIFI__", t("wifi", language))
        .replace("__SOURCES__", t("sources", language))
        .replace("__EVENTS__", t("events", language))
        .replace("__PLAY_EVERYTHING__", t("play_everything", language))
        .replace("__SORT_NAME__", t("sort_name", language))
        .replace("__SORT_NEWEST__", t("sort_newest", language))
        .replace("__MODE_ALL__", t("mode_all", language))
        .replace("__MODE_EVENT__", t("mode_event", language))
        .replace("__HIDDEN_EVENTS__", t("hidden_events", language))
        .replace("__ADD_SHARE__", t("add_share", language))
        .replace("__ADD_LOCAL__", t("add_local", language))
        .replace("__ADD_DRIVE__", t("add_drive", language))
        .replace("__LOCAL_PATH__", t("local_path", language))
        .replace("__LOCAL_NAME__", t("local_name", language))
        .replace("__LOCAL_HINT__", t("local_hint", language))
        .replace("__SHARE_NAME__", t("share_name", language))
        .replace("__SHARE_HOST__", t("share_host", language))
        .replace("__SHARE_SHARE__", t("share_share", language))
        .replace("__SHARE_USER__", t("share_user", language))
        .replace("__SHARE_PASSWORD__", t("share_password", language))
        .replace("__SHARE_MOUNT__", t("share_mount", language))
        .replace("__DRIVE_FOLDER__", t("drive_folder", language))
        .replace("__NOTICE__", t("no_photo", language))
        .replace("__PREV__", t("previous", language))
        .replace("__NEXT__", t("next", language))
        .replace("__FIRST__", t("first", language))
        .replace("__LAST__", t("last", language))
        .replace("__PAUSE__", t("pause", language))
        .replace("__INTERVAL__", t("interval", language))
        .replace("__AVAILABLE_NETWORKS__", t("available_networks", language))
        .replace("__PASSWORD__", t("password", language))
        .replace("__CONNECT__", t("connect", language))
        .replace("__CANCEL__", t("cancel", language))
        .replace("__RESCAN__", t("rescan", language))
        .replace("__I18N__", json.dumps(i18n, ensure_ascii=False))
    )
