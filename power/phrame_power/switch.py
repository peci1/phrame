"""Power switch logic (``power/phrame_power/switch.py``).

The graceful-shutdown circuit pulls GPIO17 low when the power switch is
flipped off (or when mains power starts to drop); the frame must then shut
down cleanly so the microSD is not corrupted. The legacy daemon was a 1 s
busy loop calling ``sudo shutdown -h now`` as root, with no debounce and no
hold threshold -- a momentary glitch on the line would halt the frame.

This module is the testable core: a :class:`PowerSwitch` turns raw pin
samples into a single, debounced, held shutdown decision. The thin GPIO loop
lives in :mod:`~power.phrame_power.daemon` and is verified on the hardware.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PowerSwitchConfig:
    """How the power switch is wired and when it triggers a shutdown."""

    gpio: int = 17
    active_low: bool = True  # the pin means "off requested" when LOW
    debounce_ms: int = 50  # polling interval between pin samples
    hold_ms: int = 1500  # the pin must stay active this long to trigger
    block_file: str = "~/.nopoweroff"  # maintenance override: never shut down

    def __post_init__(self) -> None:
        if self.debounce_ms <= 0:
            raise ValueError("debounce_ms must be positive")
        if self.hold_ms <= 0:
            raise ValueError("hold_ms must be positive")

    @property
    def resolved_block_file(self) -> Path:
        return Path(os.path.expanduser(self.block_file))


class PowerSwitch:
    """Turns pin samples into one debounced, held shutdown decision.

    Feed :meth:`feed` samples (a raw pin level and a monotonic timestamp); it
    calls ``shutdown`` **at most once**, when the pin has been continuously
    active for ``hold_ms`` and the maintenance override file is absent. A
    release of the pin restarts the hold window, so a glitch shorter than
    ``hold_ms`` never halts the frame.
    """

    def __init__(
        self,
        config: PowerSwitchConfig,
        *,
        shutdown: Callable[[], None],
        block_file_exists: Callable[[], bool] | None = None,
    ) -> None:
        self.config = config
        self._shutdown = shutdown
        self._block_file_exists = block_file_exists or (lambda: config.resolved_block_file.exists())
        self._active_since: float | None = None
        self._fired = False

    @property
    def fired(self) -> bool:
        """True once the shutdown has been triggered."""
        return self._fired

    def is_active(self, level: int) -> bool:
        """True when the raw ``level`` means "power off requested"."""
        return level == 0 if self.config.active_low else level == 1

    def feed(self, level: int, now: float) -> bool:
        """Feed a pin sample (raw ``level`` at monotonic time ``now`` seconds).

        Returns ``True`` only for the sample that triggered the shutdown.
        """
        if self._fired:
            return False
        if not self.is_active(level):
            self._active_since = None  # released: restart the hold window
            return False
        if self._active_since is None:
            self._active_since = now  # first active sample: start the hold
            return False
        if now - self._active_since < self.config.hold_ms / 1000.0:
            return False  # held, but not long enough yet
        if self._block_file_exists():
            return False  # maintenance override: stay up
        self._fired = True
        self._shutdown()
        return True
