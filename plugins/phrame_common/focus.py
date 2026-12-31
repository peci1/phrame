"""The single-event focus: "show only this event for now".

The phone's Sources tab (``webui/phrame_webui``) lets the owner pick one event
and see just its photos; the ordering plugin (``plugins/phrame_ordering``)
serves them and resumes the normal draw when the event runs out. The two are
separate processes, so they meet in one small file rather than in code.

Why a file in ``/run`` and not the engine's REST API or its database:

* the plugin has no settings seam over REST -- its config is not reachable from
  another process -- and adding an engine endpoint for one phone button would
  grow the patch series (ADR 0020 keeps it small);
* ``/run`` is tmpfs, so the focus costs the SD card nothing (ADR 0018) and it
  disappears by itself on a reboot -- a focus is a momentary request, not a
  setting, and a frame that restarted should not stay stuck on one event;
* both sides run as the unprivileged ``phrame`` user, so no privilege seam is
  needed either.

The event name is exactly the key the ordering plugin groups candidates by --
the indexed ``photos.event`` column, with ``""`` for the photos that have no
event (at the root of a folder, or a remote id with no folders). So the web UI
shows the names it can read from the index and the plugin recognises them.

The same seam carries the other way round: ``/run/phrame/current-event.json``
reports the event of the photo the frame is showing, which is what lets the
main tab offer "play this event" without the engine growing an endpoint it does
not have. Both files are momentary; a choice that has to survive a reboot is an
*exclusion*, not a focus, and lives in :mod:`.exclusions` instead.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: Where the focus lives. ``/run`` is tmpfs: no SD-card write, gone on reboot.
DEFAULT_FOCUS_FILE = Path("/run/phrame/event-focus.json")
FOCUS_FILE_ENV = "PHRAME_EVENT_FOCUS"

#: Where the event of the drawn photo is reported: the same directory, the same
#: lifetime -- what is on screen *now*, and gone when the frame restarts.
DEFAULT_CURRENT_EVENT_FILE = Path("/run/phrame/current-event.json")
CURRENT_EVENT_FILE_ENV = "PHRAME_CURRENT_EVENT"

#: The name the UI shows for the photos that have no event. The empty string is
#: the *value* stored in ``photos.event`` and compared by the plugin; this is
#: only a label, and it never reaches the file.
UNNAMED_LABEL = "(bez názvu)"


@dataclass(frozen=True)
class EventFocus:
    """Show only the photos of ``event``.

    ``event`` may be empty -- that is the group of photos with no event, a
    legitimate choice (it is most of a Drive library, whose ids carry no
    folders). The *presence* of a focus is the file's existence, so an empty
    event is unambiguous.
    """

    event: str

    @property
    def label(self) -> str:
        """What the UI shows for this focus."""
        return self.event or UNNAMED_LABEL


def focus_file() -> Path:
    """The focus file, overridable for tests (``PHRAME_EVENT_FOCUS``)."""
    return Path(os.environ.get(FOCUS_FILE_ENV) or DEFAULT_FOCUS_FILE)


def read_focus(path: Path | None = None) -> EventFocus | None:
    """The current focus, or ``None`` when the whole library should be shown.

    A file that cannot be read or does not hold a focus is treated as "no
    focus" and logged once: the slideshow must never fail because a scratch
    file went missing or was written half-way by a restart.
    """
    target = path or focus_file()
    try:
        data = json.loads(target.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        logger.info("ignoring an unreadable event focus %s: %s", target, error)
        return None
    if not isinstance(data, dict):
        logger.info("ignoring a malformed event focus %s", target)
        return None
    event = data.get("event")
    if not isinstance(event, str):
        logger.info("ignoring an event focus without a name: %s", target)
        return None
    return EventFocus(event)


def write_focus(event: str, path: Path | None = None) -> None:
    """Ask for ``event`` to be shown; replaces any previous focus."""
    target = path or focus_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"event": event}, separators=(",", ":"))
    # written through a temp file + rename so a reader never sees a half file;
    # on tmpfs there is nothing to fsync (ADR 0018)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(payload)
    temporary.replace(target)


def clear_focus(path: Path | None = None) -> None:
    """Go back to showing the whole library; absent is already "no focus"."""
    target = path or focus_file()
    try:
        target.unlink()
    except FileNotFoundError:
        pass
    except OSError as error:
        logger.info("could not clear the event focus %s: %s", target, error)


@dataclass(frozen=True)
class CurrentEvent:
    """The event of the photo the frame is showing.

    ``photo`` is the photo's id. The main tab does not need it -- it plays the
    event, not the photo -- but a file that names both can be read on its own
    over ssh.

    ``position`` and ``total`` are the drawn photo's 1-based place within the
    focused event and that event's photo count. They are set only while an event
    is focused and the drawn photo belongs to it, so the main tab can show the
    ordinal ("3 / 24") beside the event's name; ``None`` otherwise.
    """

    event: str
    photo: str | None = None
    position: int | None = None
    total: int | None = None

    @property
    def label(self) -> str:
        """What the UI shows for this event."""
        return self.event or UNNAMED_LABEL


def _positive_int(value: object) -> int | None:
    """A JSON field as a positive int, or ``None`` when absent or not one."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def current_event_file() -> Path:
    """The drawn-event file, overridable for tests (``PHRAME_CURRENT_EVENT``)."""
    return Path(os.environ.get(CURRENT_EVENT_FILE_ENV) or DEFAULT_CURRENT_EVENT_FILE)


def read_current_event(path: Path | None = None) -> CurrentEvent | None:
    """The event of the photo on screen, or ``None`` while it is not known.

    The main tab reads it on every poll, so -- like the focus -- a missing or
    unreadable file means "not known" and never an error.
    """
    target = path or current_event_file()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        logger.info("ignoring an unreadable drawn event %s: %s", target, error)
        return None
    if not isinstance(data, dict):
        logger.info("ignoring a malformed drawn event %s", target)
        return None
    event = data.get("event")
    if not isinstance(event, str):
        logger.info("ignoring a drawn event without a name: %s", target)
        return None
    photo = data.get("photo")
    return CurrentEvent(
        event,
        photo if isinstance(photo, str) else None,
        position=_positive_int(data.get("position")),
        total=_positive_int(data.get("total")),
    )


def write_current_event(
    event: str,
    photo: str | None = None,
    position: int | None = None,
    total: int | None = None,
    path: Path | None = None,
) -> None:
    """Report the event of the photo just drawn.

    ``position`` and ``total`` locate the photo within the focused event (the
    ordinal the main tab shows); they are written only when given, so a library
    draw leaves them out rather than storing a meaningless ``null``.

    The ordering plugin calls this on every draw, from inside the photo change,
    so a failure is logged and dropped: reporting the photo must never stop the
    frame from drawing it.
    """
    target = path or current_event_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, object] = {"event": event, "photo": photo}
        if position is not None:
            payload["position"] = position
        if total is not None:
            payload["total"] = total
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        temporary = target.with_suffix(".tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(target)
    except OSError as error:
        logger.info("could not record the drawn event %s: %s", target, error)
