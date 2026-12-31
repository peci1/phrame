"""The device profile (``input/phrame_input/profile.py``).

One profile describes a frame's input hardware: which backend drives it
(``tphat`` buttons or ``touch`` tap zones), how keys/zones map to
:class:`~input.phrame_input.actions.Action` values, and how aggressively to
debounce. The legacy code hardcoded two daemons; here the choice is data, so a
device is configured by editing a profile, not by swapping scripts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .actions import Action


class Backend(Enum):
    """The input hardware a frame uses."""

    TPHAT = "tphat"  # TPhat button board (Back/Enter/A/B/C/D)
    TOUCH = "touch"  # resistive/capacitive touch screen (tap zones)


@dataclass(frozen=True)
class TouchZone:
    """A vertical strip of the screen, as a fraction of the display width."""

    name: str
    lo: float  # inclusive lower bound
    hi: float  # exclusive upper bound

    def __post_init__(self) -> None:
        if not 0.0 <= self.lo < self.hi <= 1.0:
            raise ValueError(f"touch zone {self.name!r} must satisfy 0 <= lo < hi <= 1")

    def contains(self, fraction: float) -> bool:
        return self.lo <= fraction < self.hi


# the legacy touchscreen-control.py zones: left = prev, centre = play, right = next
DEFAULT_TOUCH_ZONES: tuple[TouchZone, ...] = (
    TouchZone("left", 0.0, 0.33),
    TouchZone("center", 0.33, 0.66),
    TouchZone("right", 0.66, 1.0),
)

# the legacy touchphat-control.py buttons. "C" plays the event of the photo on
# screen (a short press; a press while that event is already playing goes back
# to the whole library), and "D" held down re-provisions the network (see
# DEFAULT_TPHAT_LONG_BINDINGS) -- the routing picks one or the other per press,
# never both. The owner moved the Wi-Fi hold from C to D on 2026-12-30 so that C
# stays the event key.
DEFAULT_TPHAT_BINDINGS: dict[str, Action] = {
    "Enter": Action.NEXT,
    "Back": Action.PREV,
    "A": Action.PLAY_PAUSE,
    "B": Action.DELAY,
    "C": Action.FOCUS_EVENT,
    "D": Action.QR,
}

# Long-press (hold) bindings: D held down re-provisions Wi-Fi, and the
# navigation keys held down jump to an end of the focused event (Back =
# first, Enter = last; without a focus they degrade to a plain step). Only
# the TPhat has holds a button can express; a touch tap has no duration.
DEFAULT_TPHAT_LONG_BINDINGS: dict[str, Action] = {
    "Back": Action.FIRST,
    "Enter": Action.LAST,
    "D": Action.WIFI_AP,
}

DEFAULT_TOUCH_BINDINGS: dict[str, Action] = {
    "left": Action.PREV,
    "center": Action.PLAY_PAUSE,
    "right": Action.NEXT,
}


def default_bindings(backend: Backend) -> dict[str, Action]:
    """The out-of-the-box key/zone -> action map for ``backend``."""
    if backend is Backend.TPHAT:
        return dict(DEFAULT_TPHAT_BINDINGS)
    return dict(DEFAULT_TOUCH_BINDINGS)


def default_long_bindings(backend: Backend) -> dict[str, Action]:
    """The out-of-the-box key -> long-press-action map for ``backend``."""
    if backend is Backend.TPHAT:
        return dict(DEFAULT_TPHAT_LONG_BINDINGS)
    return {}


@dataclass
class DeviceProfile:
    """How one frame's input hardware is wired to actions."""

    backend: Backend
    display_width: int = 800  # normalises touch x into a fraction
    debounce_ms: int = 300  # ignore events this close to the previous one
    bindings: dict[str, Action] = field(default_factory=dict)
    # key -> action run when the key is *held* at least ``hold_ms`` (the Wifi
    # key); empty for hardware with no notion of a hold (a touch tap)
    long_bindings: dict[str, Action] = field(default_factory=dict)
    hold_ms: int = 1500  # a press held at least this long counts as "long"
    touch_zones: tuple[TouchZone, ...] = DEFAULT_TOUCH_ZONES
    # further input hardware of the same frame (the frames carry both the
    # TPhat button board and a touch screen); ``backend`` is the first one
    extra_backends: tuple[Backend, ...] = ()
    # the touch screen's input device; None = detect the first /dev/input/event*
    # that looks like a touch screen (the device node can move between boots)
    touch_device: str | None = None

    def __post_init__(self) -> None:
        if self.debounce_ms < 0:
            raise ValueError("debounce_ms must not be negative")
        if self.hold_ms < 0:
            raise ValueError("hold_ms must not be negative")
        if self.display_width <= 0:
            raise ValueError("display_width must be positive")
        if not self.bindings:
            # merge the defaults of every backend; their keys (buttons vs
            # zone names) never collide
            self.bindings = {}
            for name in self.backends:
                self.bindings.update(default_bindings(name))
        if not self.long_bindings:
            self.long_bindings = {}
            for name in self.backends:
                self.long_bindings.update(default_long_bindings(name))
        if Backend.TOUCH in self.backends and not self.touch_zones:
            raise ValueError("a touch profile needs at least one touch zone")

    @property
    def backends(self) -> tuple[Backend, ...]:
        """Every input backend of the frame, ``backend`` first."""
        return (self.backend, *self.extra_backends)

    def zone_for(self, fraction: float) -> str | None:
        """The zone name covering x ``fraction`` (0..1), or ``None``."""
        for zone in self.touch_zones:
            if zone.contains(fraction):
                return zone.name
        return None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DeviceProfile:
        """Build from a parsed profile; bad values raise from the constructors.

        The mapping comes from YAML (untyped), so its values are ``Any``; the
        enum/dataclass constructors validate them at runtime.
        """
        # "backend" is one name or a list (the frames carry both the TPhat
        # button board and a touch screen; both can run at the same time)
        raw = data.get("backend", "tphat")
        names = [str(raw)] if isinstance(raw, str) else [str(name) for name in raw]
        if not names:
            raise ValueError("the profile needs at least one backend")
        backend = Backend(names[0])
        extra = tuple(Backend(name) for name in names[1:])
        defaults: dict[str, Action] = {}
        long_defaults: dict[str, Action] = {}
        for name in (backend, *extra):
            defaults.update(default_bindings(name))
            long_defaults.update(default_long_bindings(name))
        # An explicit bindings block overrides the keys it names; it does not
        # drop the other backends' defaults. The shipped profile lists only the
        # button bindings next to its touch zones -- replacing would leave the
        # taps bound to nothing and the screen silently dead (2026-12-30).
        bindings = {
            # the defaults are already Action members; YAML gives strings
            str(key): value if isinstance(value, Action) else Action(str(value))
            for key, value in {**defaults, **dict(data.get("bindings", {}))}.items()
        }
        long_bindings = {
            str(key): value if isinstance(value, Action) else Action(str(value))
            for key, value in {
                **long_defaults,
                **dict(data.get("long_bindings", {})),
            }.items()
        }
        zones_raw = data.get("touch_zones")
        if zones_raw is None:
            zones = DEFAULT_TOUCH_ZONES
        else:
            zones = tuple(
                TouchZone(str(zone["name"]), float(zone["lo"]), float(zone["hi"]))
                for zone in zones_raw
            )
        device = data.get("touch_device")
        return cls(
            backend=backend,
            display_width=int(data.get("display_width", 800)),
            debounce_ms=int(data.get("debounce_ms", 300)),
            bindings=bindings,
            long_bindings=long_bindings,
            hold_ms=int(data.get("hold_ms", 1500)),
            touch_zones=zones,
            extra_backends=extra,
            touch_device=str(device) if device is not None else None,
        )
