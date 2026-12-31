"""The shutdown call itself (``power/phrame_power/poweroff.py``).

Kept free of any RPi.GPIO import so it can be unit-tested on a development
machine; the hardware wiring lives in ``__main__``.
"""

from __future__ import annotations

import shutil
import subprocess


def systemctl_path() -> str:
    """Resolve ``systemctl`` for this machine.

    Debian merged ``/bin`` into ``/usr/bin`` at different times, so the
    absolute path differs between releases (``/bin/systemctl`` on old
    Raspbian, ``/usr/bin/systemctl`` on Raspberry Pi OS). The sudoers rule
    in the deployment must name the same resolved path.
    """
    found = shutil.which("systemctl")
    if found is None:
        raise FileNotFoundError("systemctl not found on PATH")
    return found


def run_poweroff() -> None:
    """Halt the frame through the narrow sudoers rule (never as root)."""
    subprocess.run(["sudo", "-n", systemctl_path(), "poweroff"], check=True)
