"""A one-shot navigation request: "jump to the first/last photo of the event".

Inside a focused event the walk normally steps one photo at a time; the
owner can also ask to jump straight to its first or last photo -- from the
phone's web UI (the First/Last buttons the main tab shows in single-event
mode) or from a held TPhat key. The two requesters are separate processes
from the engine, so -- exactly like the focus (see :mod:`.focus`) -- they
meet in one small file rather than in code:

* ``/run`` is tmpfs: the request costs the SD card nothing (ADR 0018) and
  disappears by itself on a reboot -- a jump is a momentary request, not a
  setting;
* the ordering plugin consumes the request on the next photo change and
  deletes it, so whatever triggered that change (the button, or the slide
  interval landing on the same moment) gets the same answer;
* both sides run as the unprivileged ``phrame`` user, so no privilege seam
  is needed either.

The request is only meaningful while an event is focused: without a focus
the plugin ignores it (the buttons are hidden in that mode, and a held key
degrades to the normal step).
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: Where the request lives, next to the focus; tmpfs, gone on reboot.
DEFAULT_NAV_FILE = Path("/run/phrame/nav-request.json")
NAV_FILE_ENV = "PHRAME_NAV"

#: The two jumps the ordering policy understands.
FIRST = "first"
LAST = "last"
KINDS = (FIRST, LAST)


@dataclass(frozen=True)
class NavRequest:
    """Jump to the ``kind`` end of the focused event."""

    kind: str


def nav_file() -> Path:
    """The request file, overridable for tests (``PHRAME_NAV``)."""
    return Path(os.environ.get(NAV_FILE_ENV) or DEFAULT_NAV_FILE)


def read_nav(path: Path | None = None) -> NavRequest | None:
    """The pending jump, or ``None`` when there is none.

    A file that cannot be read or does not hold a known kind is treated as
    "no request" and logged: a slideshow must never fail because a scratch
    file went missing or was written half-way.
    """
    target = path or nav_file()
    try:
        data = json.loads(target.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        logger.info("ignoring an unreadable nav request %s: %s", target, error)
        return None
    if not isinstance(data, dict):
        logger.info("ignoring a malformed nav request %s", target)
        return None
    kind = data.get("kind")
    if kind not in KINDS:
        logger.info("ignoring a nav request with an unknown kind %r: %s", kind, target)
        return None
    return NavRequest(str(kind))


def write_nav(kind: str, path: Path | None = None) -> None:
    """Ask for a jump to the ``kind`` end of the focused event."""
    target = path or nav_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"kind": kind}, separators=(",", ":"))
    # written through a temp file + rename so a reader never sees a half file;
    # on tmpfs there is nothing to fsync (ADR 0018)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(payload)
    temporary.replace(target)


def clear_nav(path: Path | None = None) -> None:
    """Drop a pending request; absent is already "no request"."""
    target = path or nav_file()
    try:
        target.unlink()
    except FileNotFoundError:
        pass
    except OSError as error:
        logger.info("could not clear the nav request %s: %s", target, error)
