"""The web UI's HTTP server and JSON API.

Standard library only (``http.server``), so the web UI adds no dependency to the
frame. It serves the single-page UI (:mod:`.ui`) and a small JSON API the page's
JavaScript calls. The slideshow is driven through an injected
:class:`~.engine.SlideshowControl`, so the server is unit-testable against a fake
and does not need the frame to develop or test.

The "current photo" is the file the engine links the shown photo into (the same
file the resident fim display reads); its modification time is the photo's
version, which lets the page reload the image only when it actually changed.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.parse
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from plugins.phrame_common.focus import read_current_event, read_focus
from plugins.phrame_common.nav import KINDS as NAV_KINDS
from plugins.phrame_common.nav import write_nav

from .engine import DELAY_STEPS, SlideshowControl, interval_label
from .i18n import LANGUAGE, format_interval, t
from .shares import SHARE_FIELDS, ShareError, Shares, drive_folder_rows
from .sources import DRIVE_SOURCE, Sources
from .ui import render_page
from .wifi import Wifi, WifiError

logger = logging.getLogger(__name__)

DEFAULT_HOST = "0.0.0.0"  # reachable from the LAN (the phone is not the frame)
DEFAULT_PORT = 8081  # the engine's own WebUI is on 8080; this is the user UI

# the actions the phone can ask for
ACTIONS = frozenset({"next", "previous", "hold"})
# shows a transient message on the panel: text and how long it stays
Popup = Callable[[str, float], None]
# The popups the panel shows for actions taken from the phone -- the same
# messages and timings the physical buttons produce (input/phrame_input/feedback
# .py), so the panel says the same thing whichever control was used.
POPUPS = {"next": t("next"), "previous": t("previous")}
SHORT_POPUP = 1.5

# While the engine does not answer (restarting, or wedged), the page stops
# asking on every poll: one retry every this many seconds instead. The failing
# requests would otherwise pile up inside the engine that already struggles,
# and the page shows the last known state until it answers again.
ENGINE_RETRY_SECONDS = 15.0
# The first failure is logged with its traceback; further failures stay a
# one-line message for this long, so a long engine outage does not fill the
# journal with identical tracebacks.
DOWN_LOG_SECONDS = 60.0

# The state stream (GET /api/stream, Server-Sent Events): the page applies the
# state as the frame pushes it instead of asking for it on a one-second timer.
# Each stream samples the same state /api/state serves at this cadence and
# pushes it only when it changed. A stream that changes nothing must still not
# be silently closed by an intermediary, so it also carries a heartbeat event
# at this cadence -- the page reads it as "the stream is still alive" and keeps
# its fallback poll away.
STREAM_SAMPLE_SECONDS = 1.0
STREAM_HEARTBEAT_SECONDS = 5.0

# The deployed versions the Wi-Fi tab shows. The app version is the updater's
# marker inside the release slot (PHRAME_RELEASE, a small key=value file
# deploy/device/phrame-update.sh writes); the fleet-config version is the one
# the applied signed fleet checkout declares in its MANIFEST.json.
APP_RELEASE_MARKER = "/opt/phrame/current/PHRAME_RELEASE"
FLEET_MANIFEST = "/var/lib/phrame/updater/fleet/MANIFEST.json"


def _texts(body: dict, keys: tuple[str, ...]) -> dict[str, str] | None:
    """The named fields of a JSON body as strings, ``None`` when one is not.

    Absent and null both read as ``""`` -- an empty value is what the share
    description carries for "not given", and :class:`ShareConfig` is what says
    whether an empty one is acceptable. A *wrong* type is refused here instead:
    ``7`` must not become the string ``"7"`` and be mounted somewhere.
    """
    values: dict[str, str] = {}
    for key in keys:
        value = body.get(key)
        if value is None:
            value = ""
        if not isinstance(value, str):
            return None
        values[key] = value
    return values


def current_event() -> dict[str, object] | None:
    """The event of the photo on screen, as the page shows it (``None`` when
    the frame has not drawn one yet).

    Read from the file the ordering plugin writes on every draw, in tmpfs: the
    plugin already knows the event it drew, so this needs no engine endpoint
    (ADR 0020) and no write to the SD card. While an event is focused the file
    also carries the drawn photo's ``position`` and the event's ``total``, so the
    main tab shows the ordinal ("3 / 24") beside the event's name.
    """
    drawn = read_current_event()
    if drawn is None:
        return None
    state: dict[str, object] = {"event": drawn.event, "label": drawn.label}
    if drawn.position is not None:
        state["position"] = drawn.position
    if drawn.total is not None:
        state["total"] = drawn.total
    return state


def focus_state() -> dict[str, str] | None:
    """The focus the frame is serving, as the page shows it (``None`` for the
    whole library).

    The same seam as :func:`current_event`: the focus file lives in tmpfs and
    the ordering plugin honours it from the next photo change, so the main tab
    can say whether an event is being played without an engine endpoint.
    """
    focus = read_focus()
    return {"event": focus.event, "label": focus.label} if focus else None


def _pop_indexed_source(sources: list[dict[str, object]], name: object) -> dict[str, object] | None:
    """Remove the indexed source called ``name`` from ``sources``, in place.

    A configured share or local folder is indexed under its own name too, so the
    photo index has a row for it as well; that row is folded into the configured
    card (its count and date range) instead of standing as a second row of its
    own -- one row per source on screen, the same folding the Drive source gets.
    Returns the removed row, or ``None`` when the source is not indexed (yet).
    """
    for i, source in enumerate(sources):
        if isinstance(source, dict) and source.get("name") == name:
            return sources.pop(i)
    return None


def app_version() -> str | None:
    """The release version the frame runs, ``None`` off a frame.

    ``PHRAME_RELEASE`` is the small key=value marker the updater writes into
    the release slot (``deploy/device/phrame-update.sh``); ``current`` follows
    the A/B swap, so this is the release actually being served.
    """
    try:
        with open(APP_RELEASE_MARKER, encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("version="):
                    return line.split("=", 1)[1].strip() or None
    except OSError:
        pass
    return None


def fleet_version() -> str | None:
    """The fleet-config release applied to this frame, ``None`` when there is
    none -- read from the applied signed checkout's manifest (the same one
    ``deploy/signing/verify.sh`` checked before applying it)."""
    try:
        with open(FLEET_MANIFEST, encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, ValueError):
        return None
    version = manifest.get("config_version")
    return version if isinstance(version, str) and version else None


class WebUI:
    """The application state and operations behind the HTTP handler."""

    def __init__(
        self,
        slideshow: SlideshowControl,
        photo_path: str,
        wifi: Wifi | None = None,
        popup: Popup | None = None,
        sources: Sources | None = None,
        shares: Shares | None = None,
    ) -> None:
        self._slideshow = slideshow
        self._photo_path = photo_path
        self._wifi = wifi if wifi is not None else Wifi()
        self._sources = sources if sources is not None else Sources()
        # adding or removing a source needs the engine's configuration, so this
        # is the one collaborator that may be absent: a UI started without an
        # engine still serves photos, it just cannot change what feeds them
        self._shares = shares
        # the last interval the engine reported, so a frame that is restarting
        # does not turn the whole page into an error
        self._interval = 0
        # when the engine stops answering: until this monotonic moment the page
        # does not ask it again (see ENGINE_RETRY_SECONDS), and the timestamp of
        # the last "engine unreachable" log line (see DOWN_LOG_SECONDS)
        self._engine_down_until = 0.0
        self._down_logged_at: float | None = None
        # shows the action on the panel; None when the panel is unreachable
        self._popup = popup

    def state(self) -> dict[str, object]:
        """What the page polls.

        The pause flag is read from the engine, not remembered here: a physical
        button, the engine's own scheduler and this UI all move it, so a UI that
        kept its own copy showed the wrong icon after any of them acted.
        """
        paused: bool | None = None
        now = time.monotonic()
        if now >= self._engine_down_until:
            try:
                self._interval = self._slideshow.interval()
                paused = self._slideshow.paused()
                self._engine_down_until = 0.0
                self._down_logged_at = None
            except (OSError, RuntimeError):
                # the engine is restarting, wedged or answering with an error
                # of its own (a 500 from one of its endpoints): keep reporting
                # the last known state, and stop asking on every poll until it
                # answers again -- failing requests pile up inside an engine
                # that already struggles, and the page polls every few seconds.
                # One failing engine endpoint must not turn the whole page into
                # an error: the photo, the events and the actions still work.
                # The first failure is logged with its traceback; the rest stay
                # a one-line message so a long outage does not flood the journal.
                self._engine_down_until = now + ENGINE_RETRY_SECONDS
                if self._down_logged_at is None or now - self._down_logged_at >= DOWN_LOG_SECONDS:
                    logger.info(
                        "engine unreachable; reporting the last known state",
                        exc_info=self._down_logged_at is None,
                    )
                    self._down_logged_at = now
        return {
            "interval": self._interval,
            "paused": paused,
            "intervals": [{"seconds": step, "label": interval_label(step)} for step in DELAY_STEPS],
            "photo_version": self.photo_version(),
            # the event of that photo, so the main tab can offer to play it
            "event": current_event(),
            # the focus the frame is serving: an event on its own, or the
            # whole library -- what the main tab's indicator shows
            "focus": focus_state(),
            # the deployed releases (the app and the fleet config), which the
            # Wi-Fi tab shows at the bottom
            "app_version": app_version(),
            "fleet_version": fleet_version(),
        }

    def photo_version(self) -> float | None:
        """The shown photo's modification time, or ``None`` when there is none."""
        try:
            return os.path.getmtime(self._photo_path)
        except OSError:
            return None

    def photo(self) -> bytes | None:
        try:
            with open(self._photo_path, "rb") as handle:
                return handle.read()
        except OSError:
            return None

    def action(self, name: str) -> bool:
        """Run a slideshow action; ``False`` for an unknown name."""
        if name not in ACTIONS:
            return False
        # shown before the call: the engine takes seconds to answer while it is
        # converting photos, and a popup that arrives afterwards reads as a
        # different press (the same reason the physical buttons do it first)
        text = POPUPS.get(name)
        if name == "hold":
            text = t("playing") if self._paused() else t("pause")
        if text:
            self._say(text, SHORT_POPUP)
        if name == "next":
            self._slideshow.next()
        elif name == "previous":
            self._slideshow.previous()
        else:
            self._slideshow.toggle_hold()
        return True

    def _paused(self) -> bool:
        """Whether the frame is held right now, for the pause popup's wording."""
        try:
            return bool(self._slideshow.paused())
        except OSError:
            return False

    def set_interval(self, seconds: int) -> dict[str, object]:
        self._say(t("interval_set", value=format_interval(seconds, LANGUAGE)), 10)
        value = self._slideshow.set_interval(seconds)
        return {"interval": value, "label": format_interval(value, LANGUAGE)}

    def _say(self, text: str, timeout: float) -> None:
        """Put ``text`` on the panel; a panel that cannot be reached is not an
        error -- the phone already got its answer."""
        if self._popup is None:
            return
        try:
            self._popup(text, timeout)
        except OSError:
            logger.info("panel popup unreachable", exc_info=True)

    def wifi_state(self, *, rescan: bool = False) -> dict[str, object]:
        """The current connection, the saved connections and the networks in range."""
        return {
            "status": self._wifi.status(),
            "configured": self._wifi.configured(),
            "networks": self._wifi.scan(rescan=rescan),
        }

    def wifi_connect(self, ssid: str, password: str, security: str = "") -> None:
        """Connect to a network; raises :class:`WifiError` when nmcli refuses."""
        self._wifi.connect(ssid, password, security)

    def sources_overview(self) -> dict[str, object]:
        """The frame's sources and the indexed events, with the current focus.

        Two collaborators and two truths: the events come from the photo index,
        the configured folders from the engine's configuration. Either being
        unreachable adds an ``error`` of its own rather than blanking the other.
        """
        overview = self._sources.overview()
        if self._shares is not None:
            configured = self._shares.overview()
            problem = configured.pop("error", None)
            overview.update(configured)
            if problem:
                # both halves can be unreachable at once (a reflash, an engine
                # restart) and the owner should hear about both, not one
                first = overview.get("error")
                overview["error"] = f"{first}; {problem}" if first else problem
        # The configured Drive folders as the tab shows them: a link to the
        # cloud folder and, when a scan has described it, its name and owner
        # (the metadata the engine stores in the index, keyed by folder id).
        # With folders configured they *are* the Drive entry: the index's own
        # "Drive" card is taken out of the source list and handed over as
        # ``drive_source`` so the page folds its count and date range into the
        # folder rows -- one Drive entry on screen, not two.
        folders = overview.pop("drive_folders", None)
        meta = overview.pop("drive_meta", None)
        root_stats = overview.pop("drive_root_stats", None)
        rows = drive_folder_rows(
            folders if isinstance(folders, list) else [],
            meta if isinstance(meta, dict) else {},
            root_stats if isinstance(root_stats, dict) else {},
        )
        overview["drive_folders"] = rows
        drive: dict[str, object] | None = None
        sources = overview.get("sources")
        if rows and isinstance(sources, list):
            drive = next(
                (
                    source
                    for source in sources
                    if isinstance(source, dict) and source.get("name") == DRIVE_SOURCE
                ),
                None,
            )
            if drive is not None:
                overview["sources"] = [source for source in sources if source is not drive]
        overview["drive_source"] = drive
        # A configured share or local folder is indexed under its own name too,
        # so the index has a row for it; that row folds into the configured card
        # (the count and date range it shows under the name) instead of standing
        # as a second row of its own -- one row per source on screen, the same
        # folding the Drive source just got. The primary ``Local`` folder is not
        # configured here, so it keeps its own row in the list.
        indexed = overview.get("sources")
        if isinstance(indexed, list):
            for key in ("shares", "local_folders"):
                cfg_rows = overview.get(key)
                if not isinstance(cfg_rows, list):
                    continue
                for cfg_row in cfg_rows:
                    if not isinstance(cfg_row, dict):
                        continue
                    folded = _pop_indexed_source(indexed, cfg_row.get("name"))
                    if folded is not None:
                        # the conversion progress travels with the row, so a
                        # configured card shows its bar like any source row
                        for field in ("count", "oldest", "newest", "conversion"):
                            cfg_row[field] = folded.get(field)
            overview["sources"] = indexed
        # The kind of every indexed source row, for the page's type icon: the
        # configured rows carry the answer -- a share row is a share, a plain
        # folder row a folder -- and the two engine-owned names are constants.
        # An indexed source the configuration does not know (a folder added by
        # hand and later removed from here, say) reads as a share, the only
        # other kind a frame can have.
        kinds = {"Local": "local", DRIVE_SOURCE: "drive"}
        for key, kind in (("shares", "samba"), ("local_folders", "local")):
            listed = overview.get(key)
            if isinstance(listed, list):
                for row in listed:
                    if isinstance(row, dict) and row.get("name"):
                        kinds[str(row["name"])] = kind
        # re-read: the folding above may have replaced the list already
        shown = overview.get("sources")
        if isinstance(shown, list):
            overview["sources"] = [
                {**source, "kind": kinds.get(str(source.get("name")), "samba")}
                if isinstance(source, dict)
                else source
                for source in shown
            ]
        return overview

    def shares_manager(self) -> Shares | None:
        """The source manager, or ``None`` when this UI was started without one."""
        return self._shares

    def play_event(self, event: str | None) -> None:
        """Show only ``event`` (``None`` shows the whole library again)."""
        self._sources.play(event)
        self._redraw_now()

    def jump_event_end(self, kind: str) -> None:
        """Jump to an end of the focused event (the main tab's First/Last).

        The same one-shot tmpfs request the held TPhat keys make, followed by a
        photo change so the jump happens now; without a focus it degrades to
        the normal step (the buttons are hidden in that mode anyway).
        """
        write_nav(kind)
        self._redraw_now()

    def hide_event(self, event: str) -> None:
        """Stop drawing ``event`` for good, until the owner shows it again."""
        self._sources.hide(event)
        self._switch_away_from(event)

    def show_event(self, event: str) -> None:
        """Draw ``event`` again after it was hidden."""
        self._sources.show(event)

    def _redraw_now(self) -> None:
        """Make a source change take effect on the next draw instead of the
        scheduled one: the owner who tapped an event expects the frame to start
        showing it, not to wait out the interval -- which on a 5-minute setting
        reads as the tap being ignored.

        Best-effort: the change itself is already saved (the focus file), and a
        frame that cannot be reached picks it up at the next draw anyway, so an
        unreachable frame is logged, not raised.
        """
        try:
            self._slideshow.next()
        except OSError:
            logger.info("the frame will pick up the source change at the next draw", exc_info=True)

    def _switch_away_from(self, event: str) -> None:
        """Draw another photo now if the one on screen belongs to ``event``.

        Hiding an event while its photo is on screen should not leave that
        photo there until the next scheduled draw. Best-effort like
        :meth:`_redraw_now`: the exclusion is already saved, and the ordering
        plugin skips the event from the next draw whether or not this succeeds.
        """
        drawn = read_current_event()
        if drawn is None or drawn.event != event:
            return
        try:
            self._slideshow.next()
        except OSError:
            logger.info("the frame did not switch away from the hidden event", exc_info=True)


class _Handler(BaseHTTPRequestHandler):
    """Routes the page and the JSON API. ``webui`` is set on the subclass."""

    webui: WebUI
    server_version = "phrame-webui/1.0"

    def log_message(self, fmt: str, *args: object) -> None:
        logger.debug("%s - %s", self.address_string(), fmt % args)

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        # the photo is re-fetched on every change; never let a proxy cache it
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj: object) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _path(self) -> str:
        return urllib.parse.urlparse(self.path).path

    def _sse_write(self, event: str, data: object) -> None:
        """One Server-Sent Events frame (a named event carrying JSON)."""
        self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())

    def _stream_state(self) -> None:
        """Server-Sent Events: the state, pushed instead of polled.

        One long-lived response per phone. The loop samples the same state the
        ``/api/state`` endpoint serves -- all cheap local reads (the slide
        interval is cached, and the pause flag, the drawn event and the focus
        are tmpfs files) -- and pushes it only when it changed, so a photo
        switch lands on the page the moment it happens. A stream that changes
        nothing carries a heartbeat instead (a comment for intermediaries and a
        ``ping`` event for the page, which reads it as "still alive"); without
        it an idle connection would be closed by whatever sits in between.

        A phone that goes away (locked screen, changed network, closed tab)
        surfaces as a broken pipe on the next write, and the stream ends; the
        page's EventSource reconnects when the phone is back.
        """
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        last: dict[str, object] | None = None
        last_beat = time.monotonic()
        try:
            while True:
                state = self.webui.state()
                if state != last:
                    last = state
                    self._sse_write("state", state)
                    self.wfile.flush()
                    last_beat = time.monotonic()
                elif time.monotonic() - last_beat >= STREAM_HEARTBEAT_SECONDS:
                    self.wfile.write(b": keepalive\n\n")
                    self._sse_write("ping", {})
                    self.wfile.flush()
                    last_beat = time.monotonic()
                time.sleep(STREAM_SAMPLE_SECONDS)
        except OSError:
            # the phone went away; nothing to do but stop sampling
            logger.debug("the state stream ended (the phone went away)")

    def do_GET(self) -> None:  # noqa: N802 (BaseHTTPRequestHandler naming)
        path = self._path()
        if path in ("/", "/index.html"):
            self._send(200, render_page(LANGUAGE).encode(), "text/html; charset=utf-8")
        elif path == "/api/state":
            self._json(200, self.webui.state())
        elif path == "/api/stream":
            self._stream_state()
        elif path == "/api/photo":
            data = self.webui.photo()
            if data is None:
                self._send(404, b"", "text/plain")
            else:
                self._send(200, data, "image/jpeg")
        elif path == "/api/wifi":
            rescan = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get(
                "rescan", [""]
            )[0]
            self._json(200, self.webui.wifi_state(rescan=rescan not in ("", "0", "false")))
        elif path == "/api/sources":
            self._json(200, self.webui.sources_overview())
        else:
            self._send(404, b"Not found", "text/plain")

    def _set_excluded(self, body: dict, *, hidden: bool) -> None:
        """The hide/show pair: both take one event name and change nothing else.

        The empty name is allowed here too -- the photos with no event are a
        group like any other, and hiding it is a legitimate choice.
        """
        event = body.get("event")
        if not isinstance(event, str):
            self._json(400, {"error": "event must be a string"})
            return
        try:
            if hidden:
                self.webui.hide_event(event)
            else:
                self.webui.show_event(event)
        except OSError as error:
            # The exclusion list is the one write to the SD card this feature
            # makes (ADR 0018), so a full or worn card is a real possibility --
            # and the owner has to hear about it. Letting it escape would drop
            # the connection, and the page would show a toast for a change that
            # never happened.
            logger.exception("could not change the exclusion of the event %r", event)
            self._json(500, {"error": f"the exclusion list could not be written: {error}"})
            return
        self._json(200, {"ok": True, "event": event, "excluded": hidden})

    def _answer(self, change: Callable[[], dict[str, object]], what: str) -> None:
        """Run one source change and answer the phone with its outcome.

        A refusal the owner can act on -- a value the share refuses, a folder the
        engine will not accept -- is a 400 carrying the reason; anything the frame
        itself could not do is a 500. Either way there is an answer, because the
        page shows a toast for it and a dropped connection for nothing.
        """
        try:
            answer = change()
        except ShareError as error:
            self._json(400, {"error": str(error)})
        except OSError as error:
            logger.exception("could not change the sources (%s)", what)
            self._json(500, {"error": f"{what} failed: {error}"})
        else:
            self._json(200, answer)

    def _add_source(self, path: str, body: dict) -> None:
        """Add an SMB share (``/api/sources/smb``), a local folder
        (``/api/sources/local``) or a Drive folder.

        A share's password is not part of its description: it goes to the root
        helper on stdin and is never logged, never in an argv and never stored --
        the credentials file the helper writes holds it, at mode 0600.
        """
        manager = self.webui.shares_manager()
        if manager is None:
            self._json(503, {"error": "this UI has no engine to add a source to"})
            return
        if "/local" in path:
            # the name is optional: the engine derives a missing one from the
            # folder's own name, and the form marks it optional
            folder_path = body.get("path")
            name = body.get("name", "")
            if not isinstance(folder_path, str) or not isinstance(name, str):
                self._json(400, {"error": "path must be a string"})
                return
            self._answer(lambda: manager.add_local_folder(folder_path, name), "adding the folder")
        elif "/smb" in path:
            # ``mount_point`` is not one of ``SHARE_FIELDS``: it is optional and
            # defaults to the frame's own mount directory. It is read here
            # anyway, because the form offers it and a field this route dropped
            # would install the share somewhere the owner did not ask for.
            share = _texts(body, (*SHARE_FIELDS, "mount_point", "password"))
            if share is None:
                self._json(400, {"error": "every field of a share must be a string"})
                return
            password = share.pop("password")
            self._answer(lambda: manager.add_share(share, password), "adding the share")
        else:
            folder = body.get("folder")
            if not isinstance(folder, str):
                self._json(400, {"error": "folder must be a string"})
                return
            self._answer(lambda: manager.add_drive_folder(folder), "adding the folder")

    def _remove_source(self, path: str, body: dict) -> None:
        """Remove an SMB share by its mount point, a local folder by its path,
        or a Drive folder by its id."""
        manager = self.webui.shares_manager()
        if manager is None:
            self._json(503, {"error": "this UI has no engine to remove a source from"})
            return
        if "/smb" in path:  # the route is ``/api/sources/smb/remove``
            mount_point = body.get("mount_point")
            if not isinstance(mount_point, str):
                self._json(400, {"error": "mount_point must be a string"})
                return
            self._answer(lambda: manager.remove_share(mount_point), "removing the share")
        elif "/local" in path:
            folder_path = body.get("path")
            if not isinstance(folder_path, str):
                self._json(400, {"error": "path must be a string"})
                return
            self._answer(lambda: manager.remove_local_folder(folder_path), "removing the folder")
        else:
            folder = body.get("folder")
            if not isinstance(folder, str):
                self._json(400, {"error": "folder must be a string"})
                return
            self._answer(lambda: manager.remove_drive_folder(folder), "removing the folder")

    def do_POST(self) -> None:  # noqa: N802
        path = self._path()
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            self._json(400, {"error": "invalid JSON"})
            return
        if not isinstance(body, dict):
            self._json(400, {"error": "expected a JSON object"})
            return
        if path == "/api/action":
            name = body.get("action", "")
            if self.webui.action(name if isinstance(name, str) else ""):
                self._json(200, {"ok": True})
            else:
                self._json(400, {"error": f"unknown action: {name!r}"})
        elif path == "/api/interval":
            seconds = body.get("interval", body.get("seconds"))
            if not isinstance(seconds, int) or isinstance(seconds, bool):
                self._json(400, {"error": "interval must be a whole number of seconds"})
            else:
                self._json(200, self.webui.set_interval(seconds))
        elif path == "/api/wifi/connect":
            ssid = body.get("ssid", "")
            password = body.get("password", "")
            if not isinstance(ssid, str) or not isinstance(password, str):
                self._json(400, {"error": "ssid and password must be strings"})
            else:
                try:
                    self.webui.wifi_connect(ssid, password, str(body.get("security", "")))
                except WifiError as error:
                    self._json(400, {"error": str(error)})
                else:
                    self._json(200, {"ok": True})
        elif path == "/api/sources/play":
            # ``event`` absent or null means "back to the whole library"; the
            # empty string is a real event -- the photos that have no event
            if "event" not in body or body["event"] is None:
                self.webui.play_event(None)
                self._json(200, {"ok": True, "event": None})
            elif isinstance(body["event"], str):
                self.webui.play_event(body["event"])
                self._json(200, {"ok": True, "event": body["event"]})
            else:
                self._json(400, {"error": "event must be a string or null"})
        elif path == "/api/nav":
            kind = body.get("kind", "")
            if kind not in NAV_KINDS:
                self._json(400, {"error": f"kind must be one of: {', '.join(NAV_KINDS)}"})
            else:
                self.webui.jump_event_end(str(kind))
                self._json(200, {"ok": True, "kind": kind})
        elif path in ("/api/sources/hide", "/api/sources/show"):
            self._set_excluded(body, hidden=path.endswith("/hide"))
        elif path in ("/api/sources/smb", "/api/sources/local", "/api/sources/drive"):
            self._add_source(path, body)
        elif path in (
            "/api/sources/smb/remove",
            "/api/sources/local/remove",
            "/api/sources/drive/remove",
        ):
            self._remove_source(path, body)
        else:
            self._send(404, b"Not found", "text/plain")


def make_server(
    slideshow: SlideshowControl,
    photo_path: str,
    wifi: Wifi | None = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    popup: Popup | None = None,
    sources: Sources | None = None,
    shares: Shares | None = None,
) -> ThreadingHTTPServer:
    """A server for ``slideshow`` serving the photo at ``photo_path``."""
    app = WebUI(slideshow, photo_path, wifi, popup, sources, shares)

    class Handler(_Handler):
        # ``app`` (not ``webui``) so the class body reads the closure variable
        # instead of the name being bound -- ``webui = webui`` is a NameError.
        webui = app

    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    return httpd
