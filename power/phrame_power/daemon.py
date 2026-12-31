"""The power-switch daemon loop (``power/phrame_power/daemon.py``).

The polling loop itself is hardware-free and unit-tested: it reads the pin
through an injected ``read_pin``, advances an injected clock, and stops when
the :class:`~power.phrame_power.switch.PowerSwitch` fires. The thin RPi.GPIO
wiring lives in ``__main__`` and is verified on the Raspberry Pi.
"""

from __future__ import annotations

from collections.abc import Callable

from .switch import PowerSwitch, PowerSwitchConfig


def run(
    config: PowerSwitchConfig,
    *,
    read_pin: Callable[[], int],
    now: Callable[[], float],
    sleep: Callable[[float], None],
    poweroff: Callable[[], None],
) -> None:
    """Poll the power switch until it triggers a shutdown.

    Returns when the switch has fired; ``poweroff`` is called exactly once
    (the :class:`PowerSwitch` guards against repeats). ``sleep`` receives the
    ``debounce_ms`` polling interval in seconds.
    """
    switch = PowerSwitch(config, shutdown=poweroff)
    interval = config.debounce_ms / 1000.0
    while not switch.fired:
        switch.feed(read_pin(), now())
        sleep(interval)
