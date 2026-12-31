"""Input actions and the executor seam (``input/phrame_input/actions.py``).

The input daemon turns physical events (a button release, a screen tap) into
:class:`Action` values and hands them to an :class:`ActionExecutor`. On the
frame the executor calls the engine's REST API; in tests it is a recorder.
Keeping the executor behind a protocol is what makes the routing testable on
the host.
"""

from __future__ import annotations

from enum import Enum
from typing import Protocol, runtime_checkable


class Action(Enum):
    """What the frame does in response to an input event."""

    NEXT = "next"
    PREV = "prev"
    FIRST = "first"  # jump to the focused event's first photo (a held key)
    LAST = "last"  # jump to the focused event's last photo (a held key)
    PLAY_PAUSE = "play_pause"
    QR = "qr"  # show the LAN web-UI QR code
    DELAY = "delay"  # cycle the slideshow delay
    RANDOM = "random"  # toggle between a random draw and chronological order
    FOCUS_EVENT = "focus_event"  # play the event of the photo on screen (or clear it)
    WIFI_AP = "wifi_ap"  # re-provision Wi-Fi: access point + captive portal


@runtime_checkable
class ActionExecutor(Protocol):
    """Runs :class:`Action`s; the engine REST client implements this."""

    def execute(self, action: Action) -> None: ...


class RecordingExecutor:
    """An in-memory :class:`ActionExecutor` for tests; collects what it ran."""

    def __init__(self) -> None:
        self.seen: list[Action] = []
        # the daemon drops every non-Wi-Fi action while this is set (the
        # provisioning access point is up); tests set it to simulate AP mode
        self.ap_active = False

    def execute(self, action: Action) -> None:
        self.seen.append(action)
