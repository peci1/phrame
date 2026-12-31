"""Power-switch daemon entry point (hardware; verified on the Raspberry Pi).

Wires the testable :func:`~power.phrame_power.daemon.run` loop to RPi.GPIO,
the monotonic clock and ``systemctl poweroff``. The daemon runs unprivileged
and reaches ``poweroff`` through a narrow sudoers rule naming the resolved
``systemctl`` path, never as root.
"""

from __future__ import annotations

import time

import RPi.GPIO as GPIO

from .daemon import run
from .poweroff import run_poweroff
from .switch import PowerSwitchConfig


def main() -> int:
    config = PowerSwitchConfig()
    pull = GPIO.PUD_DOWN if config.active_low else GPIO.PUD_UP
    GPIO.setmode(GPIO.BCM)
    GPIO.setup(config.gpio, GPIO.IN, pull_up_down=pull)
    try:
        run(
            config,
            read_pin=lambda: GPIO.input(config.gpio),
            now=time.monotonic,
            sleep=time.sleep,
            poweroff=run_poweroff,
        )
    except KeyboardInterrupt:  # pragma: no cover - interactive only
        pass
    finally:
        GPIO.cleanup()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
