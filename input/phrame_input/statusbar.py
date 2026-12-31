"""Transient statusbar popups in fim, in the lat2-console encoding.

fim draws its status bar from a few internal variables and accepts commands on
a local socket -- the ``nc -l 127.0.0.1 9999`` the ``phrame-fim`` wrapper runs
inside fim's ``-c`` loop. The input daemon pushes a short message there when a
button is pressed (the original frames showed exactly these popups:
``Přehrávání`` / ``Pauza`` / ``Interval: X``), encoded with the
:mod:`lat2-console <.console_codec>` charmap so the Czech text renders.

The commands below were verified against the frame's framebuffer:

* showing a popup sets ``_display_status=1`` and ``_display_status_fmt`` to the
  text (``_info_fmt_str`` to a blank so the default info line does not also
  draw);
* hiding sets ``_display_status=0`` (plus the bar/busy flags) and redisplays.
  Hiding must go through ``_display_status=0`` and *not* by emptying
  ``_display_status_fmt`` -- an empty format string makes fim fall back to the
  default info line (resolution / filename), which the frame must not show. The
  stale format left behind is never drawn while ``_display_status=0``, and the
  engine's ``reload`` (photo change) does not reset it, so the bar stays clean.

fim serves one socket connection at a time, and the engine connects to the same
socket to send ``reload``; a send therefore retries briefly until the socket is
free. A statusbar that cannot be reached is logged and skipped -- it is
informational and must never take the input daemon down.
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from collections.abc import Callable
from typing import Any

from .console_codec import encode

logger = logging.getLogger(__name__)

# Hide the status bar (the original frames' show_statusbar(False)). Verified to
# clear both fim's default info line and an explicit popup, and to survive the
# engine's reload. See the module docstring for why the format strings are left
# untouched.
_HIDE = b"_display_status=0; _display_status_bar=0; _display_busy=0; redisplay;"

# Show `text` as a popup. The text is encoded by the caller-agnostic `encode`.
_SHOW = b"_display_status=1; _display_status_fmt='%s'; _info_fmt_str=' '; redisplay;"


class Statusbar:
    """Shows transient text popups in fim's statusbar.

    Every command goes out on a fresh connection that is closed immediately
    (fim handles one connection at a time); a send retries briefly so it does
    not lose the race with the engine's ``reload``.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9999,
        *,
        timeout: float = 1.0,
        retries: int = 20,
        retry_delay: float = 0.05,
        # An injection seam for tests: any callable returning a context manager
        # with ``sendall`` (the default is ``socket.create_connection``).
        connect: Callable[..., Any] = socket.create_connection,
    ) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout
        self._retries = retries
        self._retry_delay = retry_delay
        self._connect = connect
        self._lock = threading.Lock()
        self._hide_timer: threading.Timer | None = None

    def hide_default(self) -> None:
        """Hide fim's default status bar (the info line); call once at startup."""
        self._send(_HIDE)

    def show(self, text: str, timeout: float | None = None) -> None:
        """Show ``text`` as a popup, hiding it again after ``timeout`` seconds.

        ``timeout`` of ``None`` leaves the popup up until the next
        :meth:`show` / :meth:`hide`. A new popup cancels a pending auto-hide.
        """
        payload = _SHOW % encode(text)
        self._send(payload)
        self._reschedule_hide(timeout)

    def hide(self) -> None:
        """Hide the popup now (cancels a pending auto-hide)."""
        self._cancel_hide()
        self._send(_HIDE)

    def close(self) -> None:
        """Stop a pending auto-hide (the daemon is going away)."""
        self._cancel_hide()

    # -- internals ---------------------------------------------------------

    def _reschedule_hide(self, timeout: float | None) -> None:
        with self._lock:
            if self._hide_timer is not None:
                self._hide_timer.cancel()
                self._hide_timer = None
            if timeout is not None:
                timer = threading.Timer(timeout, self.hide)
                timer.daemon = True  # never keep the process alive
                self._hide_timer = timer
                timer.start()

    def _cancel_hide(self) -> None:
        with self._lock:
            if self._hide_timer is not None:
                self._hide_timer.cancel()
                self._hide_timer = None

    def _send(self, payload: bytes) -> None:
        for attempt in range(self._retries):
            try:
                with self._connect((self._host, self._port), timeout=self._timeout) as sock:
                    sock.sendall(payload)
                return
            except OSError:
                if attempt + 1 < self._retries:
                    time.sleep(self._retry_delay)
        logger.warning(
            "fim statusbar unreachable at %s:%s; popup not shown", self._host, self._port
        )
