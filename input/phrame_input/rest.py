"""The engine REST executor (``input/phrame_input/rest.py``).

Turns :class:`~input.phrame_input.actions.Action` values into calls to the
engine's localhost REST API -- the frame's only control plane. It uses the
standard library only (``urllib``), so the input daemon adds no dependency the
engine's venv does not already have.

On a frame without configured users the API needs no login and no CSRF token
(verified on the bench): commands run at ``GET /api/action=<name>`` with an
optional ``?argument=``, and settings are read and changed at ``/api/settings``.
A command the frame cannot run right now (e.g. *next* while it is changing the
photo, or a settings change while the WebUI has unsaved edits) is refused with
``409``; that is a normal "not now", so it is logged and skipped rather than
raised -- one busy frame must not spam the journal or take the daemon down.
"""

from __future__ import annotations

import json
import logging
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

from plugins.phrame_common.focus import (
    clear_focus,
    read_current_event,
    read_focus,
    write_focus,
)
from plugins.phrame_common.nav import clear_nav, write_nav

from .actions import Action
from .connection import is_connected, local_address

logger = logging.getLogger(__name__)

# the frame's simplified web UI (phrame-webui.service), shown as a QR
WEBUI_PORT = 8081

# The slideshow intervals (seconds) the DELAY action cycles through: the same
# ones the old frame software used (the engine's floor is 2 s since engine
# patch 0010; the old 180 s bound was the Waveshare advice for e-Paper panels,
# which this HDMI/LCD frame is not).
DELAY_STEPS: tuple[int, ...] = (2, 5, 15, 60, 300, 3600)


def next_delay_step(current: int, steps: tuple[int, ...] = DELAY_STEPS) -> int:
    """The interval after ``current``: the next larger step, wrapping around.

    A value that is not one of the steps (left there by the WebUI, say) jumps to
    the smallest step above it, or wraps to the smallest step.
    """
    return next((step for step in steps if step > current), steps[0])


class RestExecutor:
    """Runs input actions against the engine's localhost REST API.

    The HTTP opener is injectable (a callable taking a
    :class:`urllib.request.Request` and a ``timeout`` and returning a context
    manager with ``read()``), so the routing is unit-testable without a frame.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080",
        timeout: float = 10.0,
        opener: Callable[..., Any] | None = None,
        run_command: Callable[[Sequence[str]], Any] | None = None,
        connected: Callable[[], bool] | None = None,
        address: Callable[[], str | None] | None = None,
        show_qr: Callable[[], None] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen
        self._run = run_command or (lambda argv: subprocess.run(argv, check=False))
        self._connected = connected or is_connected
        self._address = address or local_address
        # Public so the entry point can wire the panel popup in *after* this
        # executor exists -- the popup needs ``web_ui_url``, which lives here.
        self.show_qr = show_qr or (lambda: None)
        # the slide interval, cached so a DELAY press can show the next step
        # without asking the engine first (see :meth:`current_delay`)
        self._delay: int | None = None
        # whether photos are drawn at random, for the same reason; None means
        # "not read yet", and the shipped config defaults it to on
        self._random: bool | None = None
        # whether a provisioning access-point session is running (see
        # :meth:`ap_active`); set synchronously so a press is answered at once
        self._ap_active = False
        # the background session thread (set by :meth:`_start_ap`); the daemon
        # never touches it, tests join it
        self._ap_thread: threading.Thread | None = None

    def web_ui_url(self) -> str | None:
        """The simplified web UI's address, or ``None`` when the frame is offline."""
        host = self._address()
        return None if host is None else f"http://{host}:{WEBUI_PORT}"

    def execute(self, action: Action) -> None:
        """Run ``action``; raises only on a real failure, which the daemon logs."""
        if action is Action.NEXT:
            self._run_command("next")
        elif action is Action.PREV:
            self._run_command("previous")
        elif action is Action.PLAY_PAUSE:
            self._run_command("hold", argument="toggle")
        elif action is Action.DELAY:
            # the feedback layer drives this itself (it knows the next step and
            # shows it first); reaching here means it could not read the engine
            step = next_delay_step(self.current_delay() or DELAY_STEPS[0])
            self.set_delay(step)
        elif action is Action.RANDOM:
            self.toggle_random()
        elif action is Action.FOCUS_EVENT:
            self.toggle_event_focus()
        elif action is Action.FIRST:
            self.jump_event_end("first")
        elif action is Action.LAST:
            self.jump_event_end("last")
        elif action is Action.QR:
            self.show_web_ui_qr()
        elif action is Action.WIFI_AP:
            self._raise_ap()
        else:  # pragma: no cover - a new Action without a branch is a bug
            logger.warning("No handler for input action %r", action)

    # -- the Wi-Fi key -----------------------------------------------------

    def show_web_ui_qr(self) -> None:
        """The QR key: a QR of the web UI, or re-provisioning when offline.

        With no network there is no address to encode and no phone that could
        reach one, so the same press has to do what the Wi-Fi key does -- bring
        the access point up instead.
        """
        if not self._connected():
            logger.info("QR pressed while offline: raising the access point instead")
            self._raise_ap()
            return
        url = self.web_ui_url()
        if url is None:
            logger.info("QR pressed but the frame has no address; nothing to show")
            return
        logger.info("QR pressed: %s", url)
        self.show_qr()

    @property
    def ap_active(self) -> bool:
        """Whether a provisioning access-point session is running.

        The Wi-Fi key is a toggle: it raises the access point and the same key
        (a press of any length -- the daemon maps the key's short press to it
        too while the AP is up) brings it back down. The daemon reads this to
        drop the other keys while a session runs -- the slideshow is down then,
        and a queued press is what replayed in a burst when a blocked session
        finally returned (the 2026-12-31 finding).
        """
        return self._ap_active

    def _raise_ap(self) -> None:
        # The Wi-Fi key toggles the access point: up when it is down, back to
        # playback when it is up. Leaving AP mode from the button is the owner's
        # way out of an abandoned provisioning attempt.
        if self._ap_active:
            self._cancel_ap()
        else:
            self._start_ap()

    def _start_ap(self) -> None:
        # `phrame-ap` runs for as long as the provisioning session lasts
        # (minutes), so it must not block the input loop: a blocked loop is
        # what made every press pile up in the queue and replay on return. The
        # session runs in a thread; the flag clears when it ends, whichever way
        # it ends (a connect, a timeout, or a cancel). Not an engine REST call:
        # re-provisioning is a privileged host action (`sudo -n`, the grant in
        # sudoers-phrame-ap is passwordless or it fails).
        logger.info("Wi-Fi key: raising the access point")
        self._ap_active = True
        # Kept so a test can join the session; the daemon never touches it.
        self._ap_thread = threading.Thread(
            target=self._run_ap_session, name="phrame-ap", daemon=True
        )
        self._ap_thread.start()

    def _run_ap_session(self) -> None:
        try:
            # `phrame-ap` stops the slideshow, raises the access point + captive
            # portal, shows the QR and restores the slideshow on completion.
            result = self._run(["sudo", "-n", "/usr/local/bin/phrame-ap"])
            code = getattr(result, "returncode", 0)
            if code not in (0, None):
                logger.warning("phrame-ap exited %s", code)
        except Exception:
            logger.exception("phrame-ap failed")
        finally:
            self._ap_active = False

    def _cancel_ap(self) -> None:
        # The owner is abandoning the access point. The helper stops
        # provisioning and takes the AP down; `phrame-ap`'s own cleanup -- still
        # running, unblocked now that provisioning is gone -- restores fim and
        # the engine, so the slideshow comes back by itself.
        logger.info("Wi-Fi key: cancelling the access point, back to playback")
        try:
            result = self._run(["sudo", "-n", "/usr/local/bin/phrame-ap-cancel"])
            code = getattr(result, "returncode", 0)
            if code not in (0, None):
                logger.warning("phrame-ap-cancel exited %s", code)
        except Exception:
            logger.exception("could not cancel the access point")

    # -- commands ---------------------------------------------------------

    def _run_command(self, name: str, argument: str = "") -> None:
        query = f"?{urllib.parse.urlencode({'argument': argument})}" if argument else ""
        self._request("GET", f"/api/action={name}{query}")

    # -- the settings the statusbar announces -----------------------------

    @property
    def random(self) -> bool:
        """Whether photos are drawn at random (the shipped default)."""
        return True if self._random is None else self._random

    def current_delay(self) -> int | None:
        """The slide interval, read once and then cached.

        The statusbar feedback shows the next step *before* acting on the press,
        so this must not be on the press path: reading the engine's settings
        takes seconds while it is busy converting photos. ``None`` when the
        engine cannot answer, which leaves the caller to fall back.
        """
        if self._delay is None:
            try:
                self._delay = self._read_slide_interval()
            except (RuntimeError, ValueError, OSError):
                logger.warning("could not read the slide interval", exc_info=True)
        return self._delay

    def set_delay(self, seconds: int) -> None:
        """Set the slide interval, and remember it as this daemon's own value."""
        self._delay = seconds
        self._patch_settings({"slide_interval": seconds})
        logger.info("slide interval set to %ss", seconds)

    def toggle_random(self) -> bool:
        """Switch between a random draw and chronological order; return the new
        mode (``True`` random).

        The engine's ``Filtering.randomize`` is the switch: with it on the
        ordering plugin draws batches, with it off the plugin defers and the
        engine walks the photos in its sorted (chronological) order -- the old
        app's ``sequential``.
        """
        state = not self.random
        self._patch_settings({"randomize": int(state)})
        self._random = state
        logger.info("random selection %s", "on" if state else "off (chronological)")
        return state

    # -- the event key ----------------------------------------------------

    def toggle_event_focus(self) -> None:
        """Play the event of the photo on screen, or clear the focus.

        The C key. With the whole library showing, a press focuses the event of
        the photo currently on screen -- the same request the web UI's "play this
        event" makes, through the same tmpfs seam the ordering plugin reads
        (``plugins/phrame_common/focus``). A press while an event is focused goes
        back to the whole library. The focus is a momentary request (tmpfs), so a
        reboot clears it like any other.
        """
        if read_focus() is not None:
            clear_focus()
            logger.info("event focus cleared; drawing the whole library")
            self._redraw_now()
            return
        drawn = read_current_event()
        if drawn is None:
            logger.info("no event to focus: the frame has not drawn a photo yet")
            return
        write_focus(drawn.event)
        logger.info("event focus set to %r", drawn.event)
        self._redraw_now()

    def jump_event_end(self, kind: str) -> None:
        """Jump to an end of the focused event (a held Back/Enter key).

        The same one-shot tmpfs request the web UI's First/Last buttons make
        (``plugins/phrame_common/nav``), followed by a photo change so the
        jump happens now instead of at the next draw. The ordering plugin
        consumes the request; without a focus it degrades to the normal step.
        """
        write_nav(kind)
        try:
            self._run_command("next")
        except (OSError, RuntimeError):
            # the request would otherwise hijack the next scheduled draw
            clear_nav()
            logger.info("the frame did not take the jump now", exc_info=True)

    def _redraw_now(self) -> None:
        """Start the new focus on the next draw instead of the scheduled one.

        Best-effort, like the web UI's: the focus is already saved, so a frame
        that cannot be reached picks it up at the next draw anyway.
        """
        try:
            self._run_command("next")
        except (OSError, RuntimeError):
            logger.info("the frame will pick up the event at the next draw", exc_info=True)

    def _read_slide_interval(self) -> int:
        data = self._request("GET", "/api/settings") or {}
        for section in data.get("sections", []):
            for setting in section.get("settings", []):
                if setting.get("name") == "slide_interval":
                    return int(setting.get("value", "0"))
        raise RuntimeError("slide_interval not found in /api/settings")

    def _patch_settings(self, values: dict[str, int]) -> None:
        self._request("PATCH", "/api/settings", body=values)

    # -- the HTTP seam ----------------------------------------------------

    def _request(self, method: str, path: str, body: dict[str, int] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with self._opener(request, timeout=self.timeout) as response:
                payload = response.read()
                return json.loads(payload) if payload else None
        except urllib.error.HTTPError as error:
            if error.code == 409:
                # The frame is busy or the WebUI has unsaved changes: a normal
                # "not now", not a failure to alarm about.
                logger.info("frame busy, skipped %s %s", method, path)
                return None
            detail = error.read().decode(errors="replace")[:200]
            raise RuntimeError(f"{method} {path} -> HTTP {error.code}: {detail}") from error
