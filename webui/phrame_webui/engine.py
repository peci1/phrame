"""The slideshow engine client the web UI drives through.

The engine (ePiframe) runs on the frame's localhost and exposes a REST API --
the frame's only control plane. The input daemon already speaks it
(``input/phrame_input/rest.py``); this is the web UI's own small client. The
two are deliberately separate services and do not share code, so the small
interval-cycle logic is repeated here rather than coupling the daemons.

The client sits behind :class:`SlideshowControl` so the server can be tested
-- and developed -- against a fake while the frame is unreachable; the real
implementation is :class:`EngineClient`.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

# Where the engine publishes what it is doing (epiframe.config.paths
# .STATUS_FILE): the systemd RuntimeDirectory of phrame-engine.service, mode
# 0600 owned by the service user -- which is the user this UI runs as. It is
# the only place the *real* play/pause state is published; the REST API's
# status carries no hold flag, so a UI that guesses it desynchronises from the
# frame the moment a physical button changes it.
DEFAULT_SERVICE_STATUS = Path("/run/epiframe/status.json")
SERVICE_STATUS_ENV = "PHRAME_SERVICE_STATUS"

# The slide intervals (seconds) the interval control cycles through -- the same
# steps as the physical delay button and the original frames (engine patch 0010
# lowered the floor to 2 s). Repeated from input.phrame_input.rest on purpose:
# the daemons stay independent (see the module docstring).
DELAY_STEPS: tuple[int, ...] = (2, 5, 15, 60, 300, 3600)

# How long a successful slide-interval read stays cached. ``/api/settings``
# makes the engine re-read its whole config file on every request and the page
# polls every few seconds, so the value -- which only changes through the
# physical delay button or this UI -- is cached briefly instead of refetched
# per poll; a stale interval for a few seconds is invisible.
INTERVAL_CACHE_SECONDS = 15.0


def next_delay_step(current: int, steps: tuple[int, ...] = DELAY_STEPS) -> int:
    """The interval after ``current``: the next larger step, wrapping around."""
    return next((step for step in steps if step > current), steps[0])


def interval_label(seconds: int) -> str:
    """A human label for ``seconds`` (``"5 min"``, ``"2 s"``, ``"1 h"``)."""
    if seconds % 3600 == 0:
        return f"{seconds // 3600} h"
    if seconds % 60 == 0:
        return f"{seconds // 60} min"
    return f"{seconds} s"


def _default_status_file() -> Path:
    return Path(os.environ.get(SERVICE_STATUS_ENV) or DEFAULT_SERVICE_STATUS)


class SlideshowControl(Protocol):
    """What the web UI needs from the slideshow."""

    def next(self) -> None:
        """Show the next photo."""

    def previous(self) -> None:
        """Show the previous photo."""

    def toggle_hold(self) -> None:
        """Pause if playing, resume if paused."""

    def interval(self) -> int:
        """The current slide interval in seconds."""

    def set_interval(self, seconds: int) -> int:
        """Set the slide interval to ``seconds``; return it."""

    def paused(self) -> bool | None:
        """Whether the slideshow is on hold, ``None`` when unknown."""


class EngineClient:
    """Talks to the engine's localhost REST API.

    Standard library only (``urllib``), like the input daemon's client, so the
    web UI adds no dependency. On a frame without configured users the API needs
    no login (verified on the bench); a command the frame cannot run right now
    (e.g. *next* while it is changing the photo) is refused with ``409`` -- a
    normal "not now", logged and skipped, not raised.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080",
        timeout: float = 10.0,
        opener: Callable[..., Any] | None = None,
        status_file: str | os.PathLike[str] | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._opener = opener or urllib.request.urlopen
        self._status_file = Path(status_file or _default_status_file())
        # (read at, interval) of the last successful settings read
        self._interval_cache: tuple[float, int] | None = None

    def next(self) -> None:
        self._command("next")

    def previous(self) -> None:
        self._command("previous")

    def toggle_hold(self) -> None:
        self._command("hold", argument="toggle")

    def interval(self) -> int:
        return self._slide_interval()

    def set_interval(self, seconds: int) -> int:
        current = self._slide_interval(fresh=True)
        self._patch_settings({"slide_interval": seconds})
        self._interval_cache = None  # the engine has a new value; read it back fresh
        logger.info("slide interval %ss -> %ss", current, seconds)
        return seconds

    def setting(self, name: str) -> str:
        """One configuration entry as the engine reports it (``""`` when absent).

        ``/api/settings`` hands the whole configuration back grouped into
        sections, so the entry is found by walking them -- there is no flat
        lookup. The values arrive as the file holds them, text: a list entry
        (``STRING_LIST``) is the raw comma-separated string.

        A document without ``sections`` is **not** an empty configuration. The
        engine refuses a change with ``409`` while its own WebUI holds unsaved
        ones and :meth:`_request` turns that into ``None``; reading that as
        "nothing configured" would have a caller append to a list it never saw
        and write the whole rest of it away.
        """
        data = self._request("GET", "/api/settings")
        if not isinstance(data, dict) or "sections" not in data:
            raise RuntimeError("the engine did not report its settings")
        for section in data["sections"]:
            for entry in section.get("settings", []):
                if entry.get("name") == name:
                    return str(entry.get("value", ""))
        return ""

    def set_settings(self, values: dict[str, Any]) -> None:
        """Set several configuration entries at once, all or nothing.

        The engine checks every value and saves none of them when one is wrong,
        so a compound change -- a folder list together with the switch that uses
        it -- arrives as the frame accepts or refuses it.

        Raises when it was refused: unlike a photo command, where ``409`` is a
        normal "not now", a refused settings change is a real failure the caller
        has to hear about, and :meth:`_request` reports it as ``None``.
        """
        if self._patch_settings(values) is None:
            raise RuntimeError("the engine did not accept the settings change")
        # the names only: a value may be a secret, and the journal is not the place
        logger.info("settings changed: %s", ", ".join(sorted(values)))

    def paused(self) -> bool | None:
        """Read the engine's published hold state (``None`` when it is absent).

        The engine writes ``{"next_update": …, "busy": …, "held": …}`` into its
        RuntimeDirectory whenever its state changes, which is the only place the
        real pause flag exists -- a physical button, the WebUI and the scheduler
        all move it, so anything else is a guess.
        """
        try:
            data = json.loads(self._status_file.read_text())
        except (OSError, ValueError):
            return None
        held = data.get("held") if isinstance(data, dict) else None
        return None if held is None else bool(held)

    # -- the REST seam -----------------------------------------------------

    def _command(self, name: str, argument: str = "") -> None:
        query = f"?{urllib.parse.urlencode({'argument': argument})}" if argument else ""
        self._request("GET", f"/api/action={name}{query}")

    def _slide_interval(self, *, fresh: bool = False) -> int:
        now = time.monotonic()
        if (
            not fresh
            and self._interval_cache is not None
            and now - self._interval_cache[0] < INTERVAL_CACHE_SECONDS
        ):
            return self._interval_cache[1]
        data = self._request("GET", "/api/settings") or {}
        for section in data.get("sections", []):
            for setting in section.get("settings", []):
                if setting.get("name") == "slide_interval":
                    value = int(setting.get("value", "0"))
                    self._interval_cache = (now, value)
                    return value
        raise RuntimeError("slide_interval not found in /api/settings")

    def _patch_settings(self, values: dict[str, Any]) -> Any:
        """The engine's answer to a settings change (``None`` when it refused)."""
        return self._request("PATCH", "/api/settings", body=values)

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        url = f"{self._base}{path}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with self._opener(request, timeout=self._timeout) as response:
                payload = response.read()
                return json.loads(payload) if payload else None
        except urllib.error.HTTPError as error:
            if error.code == 409:
                # The frame is busy changing the photo: a normal "not now".
                logger.info("frame busy, skipped %s %s", method, path)
                return None
            detail = error.read().decode(errors="replace")[:200]
            raise RuntimeError(f"{method} {path} -> HTTP {error.code}: {detail}") from error
