"""Event routing: input events to actions, with debounce.

The testable core of the input daemon. A :class:`EventRouter` is pure logic:
feed it :meth:`~EventRouter.route` events and it returns the
:class:`~input.phrame_input.actions.Action` to run, or ``None`` when the event
is debounced or unmapped. The hardware backends and the REST executor are
wired around it in :mod:`~input.phrame_input.daemon`.
"""

from __future__ import annotations

from dataclasses import dataclass

from .actions import Action
from .profile import DeviceProfile


@dataclass(frozen=True)
class Event:
    """A normalised input event from any backend.

    ``button`` is the button name (TPhat) or ``None`` for a screen tap;
    ``x`` is the tap's x coordinate in pixels (``0.0`` for buttons); ``t`` is
    the monotonic timestamp in seconds; ``held_s`` is how long the button was
    held before release (``0.0`` for a tap or a backend that cannot measure a
    hold), which is what tells a short press from a long one.
    """

    button: str | None
    x: float = 0.0
    t: float = 0.0
    held_s: float = 0.0


class EventRouter:
    """Maps events to actions and debounces rapid repeats.

    Debounce is global: an event within ``debounce_ms`` of the last *accepted*
    action is ignored, so a bouncing button or a double tap cannot fire the
    same action twice. Debounced and unmapped events do not reset the window.
    """

    def __init__(self, profile: DeviceProfile) -> None:
        self.profile = profile
        self._last_t: float | None = None

    def key_for(self, event: Event) -> str | None:
        """The binding key for ``event``: a button name or a touch zone."""
        if event.button is not None:
            return event.button
        return self.profile.zone_for(event.x / self.profile.display_width)

    def route(self, event: Event) -> Action | None:
        """The action for ``event``, or ``None`` when debounced or unmapped."""
        debounce_s = self.profile.debounce_ms / 1000.0
        if self._last_t is not None and event.t - self._last_t < debounce_s:
            return None
        key = self.key_for(event)
        if key is None:
            return None
        # A hold of at least ``hold_ms`` runs the key's long-press binding (the
        # Wifi key is D held down); a key with no long-press binding keeps its
        # short action, and a hold below the threshold is the short press.
        hold_s = self.profile.hold_ms / 1000.0
        if hold_s > 0.0 and event.held_s >= hold_s:
            long_action = self.profile.long_bindings.get(key)
            if long_action is not None:
                self._last_t = event.t
                return long_action
        action = self.profile.bindings.get(key)
        if action is None:
            return None
        self._last_t = event.t
        return action
