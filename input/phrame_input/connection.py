"""Whether the frame has a network, and its address (``connection.py``).

The Wi-Fi key's two behaviours depend on it: with no network there is nothing
to show a QR *of*, so a press must re-provision instead. Everything here is
read-only and needs no privilege -- ``nmcli device`` is world-readable -- which
is what lets the unprivileged input daemon answer the question at all.

Kept separate from the web UI's ``Wifi`` class on purpose: the two daemons stay
independent (the same reason :data:`~.rest.DELAY_STEPS` is repeated), and this
is the only part of the Wi-Fi state a button needs.
"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable, Sequence

logger = logging.getLogger(__name__)


def default_runner(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603


def _connected_device_line(output: str) -> str | None:
    """The nmcli ``device`` line's device name for a connected Wi-Fi link."""
    for line in output.splitlines():
        fields = line.strip().split(":")
        if len(fields) >= 3 and fields[1] == "wifi" and fields[2] == "connected":
            return fields[0]
    return None


def _connected_device(runner: Callable[[Sequence[str]], object]) -> str | None:
    """The nmcli device of the connected Wi-Fi link, ``None`` when offline."""
    result = runner(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device"])
    if getattr(result, "returncode", 1) != 0:
        return None
    return _connected_device_line(getattr(result, "stdout", "") or "")


def is_connected(runner: Callable[[Sequence[str]], object] | None = None) -> bool:
    """``True`` when the frame is connected to a Wi-Fi network."""
    return _connected_device(runner or default_runner) is not None


def connected_ssid(runner: Callable[[Sequence[str]], object] | None = None) -> str | None:
    """The SSID the frame is connected to, ``None`` when offline.

    ``nmcli device wifi`` marks the network in use with a leading ``*``; the
    query is world-readable like the rest of this module. The escaped colons
    in a terse value are unescaped so an SSID containing ``:`` survives.
    """
    result = (runner or default_runner)(["nmcli", "-t", "-f", "IN-USE,SSID", "device", "wifi"])
    if getattr(result, "returncode", 1) != 0:
        return None
    for line in (getattr(result, "stdout", "") or "").splitlines():
        if line.startswith("*:"):
            return line[2:].replace("\\:", ":")
    return None


def local_address(runner: Callable[[Sequence[str]], object] | None = None) -> str | None:
    """The frame's Wi-Fi address without the prefix length, for a QR."""
    run = runner or default_runner
    device = _connected_device(run)
    if device is None:
        return None
    result = run(["nmcli", "-t", "-f", "IP4.ADDRESS", "device", "show", device])
    if getattr(result, "returncode", 1) != 0:
        return None
    for line in (getattr(result, "stdout", "") or "").splitlines():
        value = line.strip().split(":", 1)[-1].strip()
        if value:
            return value.split("/", 1)[0]
    return None
