"""The shutdown call itself (``power/phrame_power/poweroff.py``).

Kept free of any RPi.GPIO import so it can be unit-tested on a development
machine; the hardware wiring lives in ``__main__``.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

# The update script creates this marker when it begins actual work (not during
# the initial "checking" phase). The power daemon checks for it to avoid
# powering off mid-update.
UPDATE_MARKER = Path("/run/phrame/update-in-progress")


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


def is_update_in_progress() -> bool:
    """Check if an update is currently in progress."""
    return UPDATE_MARKER.exists()


def wait_for_update_complete(timeout: int = 600, poll_interval: int = 5) -> bool:
    """Wait for an update to complete.

    Returns True if the update completed (or was never in progress),
    False if it timed out.
    """
    if not is_update_in_progress():
        return True

    start = time.time()
    while is_update_in_progress() and (time.time() - start) < timeout:
        time.sleep(poll_interval)

    return not is_update_in_progress()


def run_poweroff() -> None:
    """Halt the frame through the narrow sudoers rule (never as root).

    If an update is in progress, waits for it to complete (up to 10 minutes)
    before powering off. This prevents interrupting an update mid-install.
    """
    if is_update_in_progress():
        print("Update in progress, waiting for completion before poweroff...")
        if not wait_for_update_complete():
            print("Update did not complete within timeout, proceeding with poweroff")

    subprocess.run(["sudo", "-n", systemctl_path(), "poweroff"], check=True)
