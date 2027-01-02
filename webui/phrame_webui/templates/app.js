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

    // ---- loading spinner ----
    // The frame's reads and writes can take seconds -- an index query while it
    // converts photos, a Wi-Fi scan, a share install -- and without a visible
    // spinner a tap or a tab switch reads as a dead page. The ring is pure CSS
    // (a border in motion, see style.css); the label beside it, when there is
    // one, comes from the i18n table.
    const SPINNER_HTML = '<span class="spinner" aria-hidden="true"></span>';
    function loadingBox(text) {
      return (
        '<div class="loading">' + SPINNER_HTML +
        (text ? "<span>" + text + "</span>" : "") +
        "</div>"
      );
    }
    // A text button working on a frame-side change: dimmed and tap-proof (the
    // ``busy`` class carries ``pointer-events: none``, which is what stops a
    // second tap) with the spinner beside its label; the label returns when the
    // change is answered. ``disabled`` is left alone on purpose: which buttons
    // are enabled at all is the page's own state logic (a focus, a current
    // event), and a restore must not override it. Only for text buttons -- the
    // photo controls wear SVG icons and keep their own dimming.
    function setBusy(btn, busy) {
      if (busy) {
        btn.dataset.label = btn.textContent;
        btn.innerHTML = SPINNER_HTML + " " + btn.dataset.label;
        btn.classList.add("busy");
      } else {
        if (btn.dataset.label !== undefined) btn.textContent = btn.dataset.label;
        btn.classList.remove("busy");
        delete btn.dataset.label;
      }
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

    // The conversion bars live on the sources and events tabs: keep them
    // moving while either is open, so the owner watches the fill climb
    // without reloading the page. The stream does not carry the index lists
    // (a conversion lags the slideshow by design), so a slow quiet self-poll
    // is the refresh -- see conversionTimerStart below.
    function conversionTabsActive(name) {
      return name === "sources" || name === "events";
    }

    // ---- tabs ----
    function showTab(name) {
      for (const tab of ["photos", "events", "sources", "wifi"]) {
        $("tab-" + tab).classList.toggle("active", name === tab);
        $(tab + "-view").classList.toggle("active", name === tab);
      }
      if (name === "wifi") loadWifi();
      if (name === "sources" || name === "events") loadSources();
      conversionTimerStop();
      if (conversionTabsActive(name)) conversionTimerStart();
      updateScrollFab();
    }
    for (const tab of ["photos", "events", "sources", "wifi"]) {
      $("tab-" + tab).addEventListener("click", () => showTab(tab));
    }

    // ---- scrolling within a tab ----
    // The page body never scrolls: each tab's view is its own scroll
    // container (``overflow-y: auto`` on the Events, Sources and Wi-Fi
    // views). That is also why the browser's own scroll keys did nothing
    // here -- they scroll the document, which has nothing to scroll. Two
    // controls make the keys work: the keydown handler below (Home/End jump
    // to an edge, PageUp/PageDown flip a screen, the arrow keys nudge a few
    // rows -- all except while a text field has focus, where they move the
    // cursor) and the floating buttons for a phone, which has no such keys.
    // Each button shows only when its direction is available, and the pair
    // only on a tab that scrolls at all.
    const SCROLL_FAB_MIN = 32; // px of overflow before the buttons appear
    const SCROLL_EDGE_EPS = 4; // px from an edge before that button shows
    const SCROLL_ARROW_STEP = 40; // px per arrow press, a couple of list rows
    // the tab's view when it is a scroll container with something to scroll;
    // null on the photos tab (whose view does not scroll) and on a short list
    function activeScrollContainer() {
      const view = document.querySelector(".view.active");
      if (!view) return null;
      const overflow = getComputedStyle(view).overflowY;
      if (overflow !== "auto" && overflow !== "scroll") return null;
      return view.scrollHeight - view.clientHeight > SCROLL_EDGE_EPS ? view : null;
    }
    function updateScrollFab() {
      const view = activeScrollContainer();
      const room = view ? view.scrollHeight - view.clientHeight : 0;
      const show = Boolean(view) && room > SCROLL_FAB_MIN;
      $("scroll-fab").classList.toggle("shown", show);
      // the short-circuit keeps a hidden cluster from reading the null view;
      // with room > SCROLL_FAB_MIN and eps this small, at least one button
      // always shows while the cluster does
      $("scroll-top").classList.toggle("hidden", !(show && view.scrollTop > SCROLL_EDGE_EPS));
      $("scroll-bottom").classList.toggle(
        "hidden",
        !(show && room - view.scrollTop > SCROLL_EDGE_EPS)
      );
    }
    function scrollActiveViewTo(top) {
      const view = activeScrollContainer();
      if (view) view.scrollTo({ top: top, behavior: "smooth" });
    }
    $("scroll-top").addEventListener("click", () => scrollActiveViewTo(0));
    $("scroll-bottom").addEventListener("click", () => {
      const view = activeScrollContainer();
      if (view) scrollActiveViewTo(view.scrollHeight);
    });
    document.addEventListener("keydown", (e) => {
      const key = e.key;
      const isEdge = key === "Home" || key === "End";
      const isPage = key === "PageUp" || key === "PageDown";
      const isNudge = key === "ArrowUp" || key === "ArrowDown";
      if (!isEdge && !isPage && !isNudge) return;
      // never while a field has focus: there the keys move the text cursor
      const el = e.target;
      const tag = el && el.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (el && el.isContentEditable) return;
      const view = activeScrollContainer();
      if (!view) return;
      e.preventDefault();
      if (isEdge) {
        view.scrollTo({ top: key === "Home" ? 0 : view.scrollHeight, behavior: "smooth" });
      } else if (isPage) {
        // a screenful, the way the keys do on a document that does scroll
        view.scrollBy({
          top: (key === "PageUp" ? -1 : 1) * view.clientHeight,
          behavior: "smooth",
        });
      } else {
        // a few rows; "auto", so holding a key repeats crisply instead of
        // piling smooth animations on each other
        view.scrollBy({ top: (key === "ArrowUp" ? -1 : 1) * SCROLL_ARROW_STEP });
      }
    });
    // the buttons follow the scroll itself, the window, the tab -- and the
    // content: a list that loads after its tab opened grows the view, which
    // no scroll or resize reports, so the scrollable views are watched for
    // child changes (the async renders replace their rows)
    for (const id of ["events-view", "sources-view", "wifi-view"]) {
      $(id).addEventListener("scroll", updateScrollFab, { passive: true });
    }
    if (typeof MutationObserver !== "undefined") {
      const scrollFabObserver = new MutationObserver(updateScrollFab);
      for (const id of ["events-view", "sources-view", "wifi-view"]) {
        scrollFabObserver.observe($(id), { childList: true, subtree: true });
      }
    }
    window.addEventListener("resize", updateScrollFab);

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
    // ---- the state, pushed by the frame ----
    // The frame pushes its state over one long-lived stream (GET /api/stream,
    // Server-Sent Events) instead of the page asking for it on a timer: a
    // photo change lands the moment it happens, and an idle page costs no
    // requests at all. The poll below stays as the fallback -- it takes over
    // whenever the stream stops delivering (a connection error, or open but
    // silent), and EventSource reconnects on the side.
    const STREAM_STALE_MS = 20000; // no event this long: the stream is not carrying state
    const STREAM_CHECK_MS = 5000; // while the stream is healthy, re-check at this cadence
    let lastEventAt = 0;
    let streamOk = false;
    let stream = null;

    // One seam both paths go through, so a pushed state and a polled one land
    // on the page identically.
    function applyState(s, force) {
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
    }

    function connectStream() {
      if (typeof EventSource === "undefined") return; // no stream support: poll only
      stream = new EventSource("/api/stream");
      const alive = () => {
        lastEventAt = Date.now();
        streamOk = true;
      };
      stream.addEventListener("state", (e) => {
        alive();
        try {
          applyState(JSON.parse(e.data), false);
        } catch (err) {
          // a malformed frame is ignored; the next one lands
        }
      });
      // the server's heartbeat while nothing changes: no state, but the stream
      // is alive, so the fallback poll stays away
      stream.addEventListener("ping", alive);
      stream.onerror = () => {
        // the connection failed or is reconnecting (EventSource retries on its
        // own); until an event proves it is back, the fallback poll carries
        streamOk = false;
      };
    }

    // Is the stream carrying the state right now? Only while it is open, has
    // delivered an event recently and no error has been seen since.
    function streamFresh() {
      return (
        streamOk &&
        stream !== null &&
        stream.readyState === EventSource.OPEN &&
        Date.now() - lastEventAt < STREAM_STALE_MS
      );
    }

    // ---- the fallback state poll ----
    // This is what runs when the stream is not carrying the state. An
    // overloaded frame answers /api/state slowly or not at all, and a request
    // per tick would pile up on top of the frame that already struggles. So
    // exactly one state request is outstanding at a time (a tick that finds
    // one in flight is skipped), a failing poll stretches the cadence instead
    // of hammering it (schedulePoll below), and a wedged connection is cut
    // loose after a timeout so the guard is never held forever.
    const POLL_MS = 1000;
    const POLL_MAX_MS = 15000;
    const POLL_TIMEOUT_MS = 15000;
    let pollInFlight = false;
    let pollFails = 0;

    async function poll(force) {
      if (pollInFlight) return; // the frame is already answering; do not pile on
      pollInFlight = true;
      try {
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), POLL_TIMEOUT_MS);
        try {
          const r = await fetch("/api/state", { signal: ctrl.signal });
          const s = await r.json();
          applyState(s, force);
          pollFails = 0;
        } finally {
          clearTimeout(timer);
        }
      } catch (e) {
        // the frame is unreachable or wedged; keep showing the last photo and
        // let the next poll come later (schedulePoll counts the failures)
        pollFails += 1;
      } finally {
        pollInFlight = false;
      }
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
          label += " · " + currentEvent.position + " / " + currentEvent.total;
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
      const btn = $("mode-all");
      setBusy(btn, true);
      try {
        const r = await post("/api/sources/play", {});
        if (r.ok) {
          showToast(I18N.playing_all);
          await poll(true);
        } else {
          showToast(I18N.connect_failed);
        }
      } finally {
        setBusy(btn, false);
      }
    }
    $("mode-all").addEventListener("click", () => stopEvent());
    $("mode-event").addEventListener("click", async () => {
      if (!currentEvent) return;
      const btn = $("mode-event");
      setBusy(btn, true);
      try {
        const r = await post("/api/sources/play", { event: currentEvent.event });
        if (r.ok) {
          showToast(I18N.playing_event.replace("{event}", currentEvent.label));
        } else {
          showToast(I18N.connect_failed);
        }
      } finally {
        setBusy(btn, false);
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
      // a rescan asks the radio for fresh networks and takes seconds
      $("wifi-networks").innerHTML = loadingBox(I18N.scanning);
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
      // connecting can take ten seconds or more: the spinner says the page is
      // waiting on the frame, not frozen (the first setMessage below replaces
      // the whole line, spinner included, with the outcome)
      const msg = $("wifi-message");
      msg.className = "wifi-msg-pending";
      msg.innerHTML = loadingBox(I18N.connecting);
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
        appendConversionBar(info, source.conversion);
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
        appendConversionBar(info, event.conversion);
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
        // the toggle itself wears the spinner while the change is on its way
        if (isHidden) showEventAgain(event, toggle);
        else hideEvent(event, toggle);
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
    async function hideEvent(event, btn) {
      if (btn) setBusy(btn, true);
      try {
        const r = await post("/api/sources/hide", { event: event });
        if (r.ok) {
          showToast(I18N.hidden_event.replace("{event}", event || I18N.unnamed_event));
          await loadSources();
        } else {
          setSourcesMessage((r.data && r.data.error) || I18N.save_failed, "wifi-msg-err");
        }
      } finally {
        if (btn) setBusy(btn, false);
      }
    }

    async function showEventAgain(event, btn) {
      if (btn) setBusy(btn, true);
      try {
        const r = await post("/api/sources/show", { event: event });
        if (r.ok) {
          showToast(I18N.showing_again.replace("{event}", event || I18N.unnamed_event));
          await loadSources();
        } else {
          setSourcesMessage((r.data && r.data.error) || I18N.save_failed, "wifi-msg-err");
        }
      } finally {
        if (btn) setBusy(btn, false);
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
      // Every folder card carries its own count and date range: the index
      // records which configured folder every photo came from, so a Drive
      // folder stands for itself like a local folder's. Only an index that has
      // not attributed the photos to folders yet (no per-folder counts on any
      // card) falls back to the Drive source's totals -- on a plain line of
      // their own for several folders, on the single folder's card.
      const attributed = driveFolders.some(hasTotals);
      if (!attributed && drive && driveFolders.length > 1) {
        const totalsLine = document.createElement("div");
        totalsLine.className = "wifi-section";
        totalsLine.textContent = sourceTotals(drive);
        box.appendChild(totalsLine);
        appendConversionBar(totalsLine, drive.conversion);
      }
      const fallback = !attributed && driveFolders.length === 1 ? drive : null;
      for (const folder of driveFolders) box.appendChild(folderCard(folder, fallback));
    }

    // "1425 photos · 5. 5. 2018 – 28. 12. 2026" (localized, date only) -- the
    // detail line a source card shows under its name. It serves every source
    // that carries totals: the Drive folder rows, and the share and local-folder
    // cards whose indexed row the server folded into them.
    function sourceTotals(source) {
      let text = I18N.source_count.replace("{count}", String(source.count));
      if (source.oldest)
        text +=
          " · " +
          I18N.source_range
            .replace("{oldest}", formatDate(source.oldest))
            .replace("{newest}", formatDate(source.newest || ""));
      return text;
    }

    // Whether a configured row carries the indexed source folded into it (the
    // count and date range the server hands over); drives the totals line.
    function hasTotals(row) {
      return row && row.count !== undefined && row.count !== null;
    }

    // The pre-convert watcher's progress on one source or event, as a bar with
    // a count label, in two states. While the watcher is converting the group
    // (``running``) the bar is lit and says "converting" -- a photo is a minute
    // or two on a slow card, and the bar is the owner's answer to "is it doing
    // anything?". A group with photos still pending but no fresh record
    // (``queued``) gets a dimmed bar: the watcher converts newest first, so a
    // newly added source of old photos waits a long time before its first
    // conversion, and the dimmed bar says "waiting" instead of showing nothing
    // at all. ``conv`` is the server's per-row progress dict
    // (total/converted/failed/running/queued); a group with nothing pending
    // renders nothing and the row looks as before.
    function conversionBar(conv) {
      if (!conv || !conv.total || !(conv.running || conv.queued)) return null;
      const done = conv.converted || 0;
      const pct = Math.round((100 * done) / conv.total);
      const text = (conv.running ? I18N.converting : I18N.queued)
        .replace("{done}", String(done))
        .replace("{total}", String(conv.total));
      const wrap = document.createElement("div");
      wrap.className = "conv-wrap";
      const track = document.createElement("div");
      track.className = conv.running ? "conv-track" : "conv-track queued";
      track.setAttribute("role", "progressbar");
      track.setAttribute("aria-label", text);
      track.setAttribute("aria-valuemin", "0");
      track.setAttribute("aria-valuemax", String(conv.total));
      track.setAttribute("aria-valuenow", String(done));
      const fill = document.createElement("div");
      fill.className = "conv-fill";
      fill.style.width = pct + "%";
      track.appendChild(fill);
      const label = document.createElement("div");
      label.className = "conv-label";
      label.textContent = text;
      wrap.appendChild(track);
      wrap.appendChild(label);
      return wrap;
    }

    // the bar under a card's info column, if the group is converting
    function appendConversionBar(info, conv) {
      const bar = conversionBar(conv);
      if (bar) info.appendChild(bar);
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
      // the remote share (//host/...) is what the owner recognises; the local
      // mount point is an implementation detail that says nothing about where
      // the photos come from. Fall back to it for a share whose unit could not
      // be read. A NAS that is down is what the owner wants to see here: the
      // share stays listed and the engine reports its folder as unavailable.
      detail.textContent =
        (share.remote || share.mount_point) +
        " · " +
        (share.mounted ? I18N.share_mounted : I18N.share_not_mounted);
      info.appendChild(name);
      info.appendChild(detail);
      // the indexed row the server folded into this card: the count and date
      // range, so the share stands for itself in one row
      if (hasTotals(share)) {
        const totals = document.createElement("div");
        totals.className = "src-detail";
        totals.textContent = sourceTotals(share);
        info.appendChild(totals);
      }
      appendConversionBar(info, share.conversion);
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
      // the indexed row the server folded into this card: the count and date
      // range, so the folder stands for itself in one row
      if (hasTotals(row)) {
        const totals = document.createElement("div");
        totals.className = "src-detail";
        totals.textContent = sourceTotals(row);
        info.appendChild(totals);
      }
      appendConversionBar(info, row.conversion);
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
      // who the folder belongs to, on the same line as the name
      const owner = row.owner_name || row.owner_email;
      if (owner) name.appendChild(document.createTextNode(" · " + owner));
      // the folder's own count and date range -- the index attributes every
      // photo to the folder it came from -- so the card stands for itself in
      // one row, like a local folder's; an index that has not attributed the
      // photos to folders yet falls back to the handed-over totals (the Drive
      // source's)
      const shown = hasTotals(row) ? row : totals;
      if (shown) {
        const detail = document.createElement("div");
        detail.className = "src-detail";
        detail.textContent = sourceTotals(shown);
        info.appendChild(detail);
      }
      appendConversionBar(info, shown && shown.conversion);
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
        // the bin wears the spinner while the removal runs on the frame
        if (window.confirm(confirmText)) onRemove(button);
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

    async function removeShare(share, btn) {
      if (btn) setBusy(btn, true);
      setSourcesMessage(I18N.working, "wifi-msg-pending");
      try {
        const r = await post("/api/sources/smb/remove", { mount_point: share.mount_point });
        await reportChange(r, I18N.share_removed.replace("{name}", share.name));
      } finally {
        if (btn) setBusy(btn, false);
      }
    }

    async function removeLocalFolder(row, btn) {
      if (btn) setBusy(btn, true);
      try {
        const r = await post("/api/sources/local/remove", { path: row.path });
        await reportChange(r, I18N.folder_removed.replace("{folder}", row.name));
      } finally {
        if (btn) setBusy(btn, false);
      }
    }

    async function removeFolder(folder, btn) {
      if (btn) setBusy(btn, true);
      try {
        const r = await post("/api/sources/drive/remove", { folder: folder });
        const data = (r && r.data) || {};
        if (r.ok && Array.isArray(data.folders) && data.folders.length === 0) {
          // the last one: Google Drive is switched off with it, which the owner
          // must hear -- otherwise the photos simply stop arriving
          await reportChange(r, I18N.drive_switched_off);
        } else {
          await reportChange(r, I18N.folder_removed.replace("{folder}", folder));
        }
      } finally {
        if (btn) setBusy(btn, false);
      }
    }

    async function addShare() {
      const btn = $("share-save");
      setBusy(btn, true);
      setSourcesMessage(I18N.working, "wifi-msg-pending");
      try {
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
      } finally {
        setBusy(btn, false);
      }
    }

    async function addLocalFolder() {
      const btn = $("local-save");
      setBusy(btn, true);
      setSourcesMessage(I18N.working, "wifi-msg-pending");
      try {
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
      } finally {
        setBusy(btn, false);
      }
    }

    async function addDriveFolder() {
      // the engine validates the folder against the Drive API, which can take
      // seconds -- the save button says so until the answer lands
      const btn = $("drive-save");
      setBusy(btn, true);
      setSourcesMessage(I18N.working, "wifi-msg-pending");
      try {
        const folder = $("drive-folder").value.trim();
        const r = await post("/api/sources/drive", { folder: folder });
        if (r.ok) {
          $("drive-folder").value = "";
          $("drive-form").style.display = "none";
        }
        await reportChange(r, I18N.folder_added.replace("{folder}", folder));
      } finally {
        setBusy(btn, false);
      }
    }

    // One form at a time: two open forms on a phone screen are two "add" buttons
    // and no way to tell which one a tap fills.
    function showSourceForm(id, show) {
      for (const form of ["share-form", "local-form", "drive-form"])
        $(form).style.display = show && id === form ? "block" : "none";
    }

    // The add buttons wear the same type icon as the row each one creates --
    // the server for the share, the folder for the local folder, the Drive
    // mark for the Drive folder -- so a tap is told apart by its mark, and the
    // row it opens reads the same as the row it produces.
    for (const [id, kind] of [
      ["sources-add-share", "samba"],
      ["sources-add-local", "local"],
      ["sources-add-drive", "drive"],
    ]) {
      $(id).prepend(sourceIcon(kind));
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

    // the three list areas of the tab, which the index read below fills
    const SOURCES_LIST_IDS = ["sources-list", "sources-configured", "sources-events"];
    // whether the lists were ever filled: the first load shows a spinner,
    // every later load dims the content already on screen instead --
    // blanking the page would hide exactly what the owner was looking at
    let sourcesLoaded = false;

    async function loadSources(quiet) {
      // the lists are read from the engine's index, which can take seconds
      // while it converts photos. A reload keeps the content on screen, dimmed
      // and untappable, until the answer lands -- except the quiet periodic
      // one: the progress bars are the visible part of that refresh, and
      // dimming the lists every few seconds while a conversion runs would
      // fight them (the refresh never blanks the content in either mode)
      if (!quiet)
        for (const id of SOURCES_LIST_IDS) {
          const box = $(id);
          if (sourcesLoaded) box.classList.add("lists-busy");
          else box.innerHTML = loadingBox("");
        }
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
        sourcesLoaded = true;
        if (data.error) setSourcesMessage(data.error, "wifi-msg-err");
        else if (data.focus)
          setSourcesMessage(
            I18N.playing_event.replace("{event}", data.focus.label),
            "wifi-msg-ok"
          );
        else setSourcesMessage(I18N.playing_all, "");
      } catch (e) {
        // the spinner must not spin forever over an error, and a dimmed list
        // must stay readable: once the lists were filled the last content
        // stays on screen (the message line carries the failure), and only
        // the never-filled case takes the error in place of the lists
        if (!sourcesLoaded)
          for (const id of SOURCES_LIST_IDS)
            $(id).innerHTML =
              '<div class="evt-empty">' + I18N.connect_failed + "</div>";
        setSourcesMessage(I18N.connect_failed, "wifi-msg-err");
      } finally {
        for (const id of SOURCES_LIST_IDS) $(id).classList.remove("lists-busy");
      }
    }

    // While a sources/events tab is open, the lists refresh on a fixed cadence
    // (quietly: no spinner, no dimming), so the conversion bars climb as the
    // watcher converts. 10 s: the fill moves once per converted photo anyway.
    // The refreshes reschedule themselves *after* the load settles -- a read
    // that takes seconds while the index is busy must not stack up into
    // several requests at once.
    const CONVERSION_REFRESH_MS = 10000;
    let conversionTimer = null;

    function conversionTimerStart() {
      if (conversionTimer !== null) return;
      const tick = async () => {
        await loadSources(true);
        // the tab may have been closed while the load was in flight
        if (conversionTimer !== null)
          conversionTimer = setTimeout(tick, CONVERSION_REFRESH_MS);
      };
      conversionTimer = setTimeout(tick, CONVERSION_REFRESH_MS);
    }

    function conversionTimerStop() {
      if (conversionTimer !== null) {
        clearTimeout(conversionTimer);
        conversionTimer = null;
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
      const btn = $("sources-play-all");
      setBusy(btn, true);
      try {
        const r = await post("/api/sources/play", {});
        if (r.ok) {
          showToast(I18N.playing_all);
          await loadSources();
        }
      } finally {
        setBusy(btn, false);
      }
    });

    // ---- start ----
    setPlayIcon();
    poll(true);
    connectStream();
    // The background loop tracks the switches the frame makes on its own -- the
    // slide interval landing, a physical button -- which the action loop above
    // does not cover. While the stream is healthy it sends nothing at all: the
    // state arrives pushed, and the loop is only a health re-check. When the
    // stream stops delivering (a connection error, or open but silent) the same
    // loop becomes the data path again -- one request at a time, the cadence
    // stretching (1 s, 2 s, 4 s, ... up to POLL_MAX_MS) while the frame
    // struggles -- until the stream takes over back.
    function schedulePoll() {
      const delay = streamFresh()
        ? STREAM_CHECK_MS
        : Math.min(POLL_MS * 2 ** pollFails, POLL_MAX_MS);
      setTimeout(async () => {
        if (!streamFresh()) await poll(false);
        schedulePoll();
      }, delay);
    }
    schedulePoll();
