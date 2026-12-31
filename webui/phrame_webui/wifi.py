"""Wi-Fi operations for the phone web UI.

Reading the current connection is a read-only ``nmcli`` query the unprivileged
``phrame`` user may run, so :class:`Wifi` runs it directly. Two things need root
and go through the ``phrame-wifi`` helper over a narrow sudoers rule:

* **changing the network** -- the passphrase travels on the helper's stdin, never
  on a command line,
* **rescanning** -- ``nmcli device wifi rescan`` is refused with ``not
  authorized`` for a non-root caller (measured on the frame), which is why a
  rescan run unprivileged only ever redrew NetworkManager's cached list.

The nmcli seams are injectable so the whole class is unit-tested on the host with
recorded argv and canned output (the same approach as the provisioning module's
``Nmcli``); only the effects need the frame.
"""

from __future__ import annotations

import logging
import subprocess
import time
from collections.abc import Callable

logger = logging.getLogger(__name__)

# A rescan samples the radio a few times, a moment apart: one pass over the
# channels does not hear every network (see :meth:`Wifi.scan`).
RESCAN_SAMPLES = 3
RESCAN_INTERVAL = 1.0

# The frame's Wi-Fi radio.
WIFI_INTERFACE = "wlan0"
# The root-run Wi-Fi helper (installed by setup.sh; phrame runs it via sudoers).
WIFI_HELPER = "/usr/local/bin/phrame-wifi"

# Runner seams: a read runner takes an argv; the helper runner takes the argv and
# the passphrase to feed the helper's stdin (empty for the commands that need
# none, e.g. rescan).
Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
HelperRunner = Callable[[list[str], str], "subprocess.CompletedProcess[str]"]


def default_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def default_helper_runner(argv: list[str], password: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, input=password, capture_output=True, text=True, check=False)


def _unescape(value: str) -> str:
    """Undo nmcli's ``-t`` field escaping (``\\:`` and ``\\\\``)."""
    return value.replace("\\\\", "\x00").replace("\\:", ":").replace("\x00", "\\")


class WifiError(RuntimeError):
    """A Wi-Fi operation that should have worked did not."""


class Wifi:
    """Reads the Wi-Fi state and connects to networks."""

    def __init__(
        self,
        *,
        runner: Runner = default_runner,
        helper_runner: HelperRunner = default_helper_runner,
        interface: str = WIFI_INTERFACE,
    ) -> None:
        self._run = runner
        self._helper = helper_runner
        self._interface = interface

    def configured(self) -> list[dict[str, object]]:
        """Every saved Wi-Fi connection, connected ones first.

        nmcli's connection list carries no password, so this is safe to hand to
        the UI; the tab shows the names so the owner can see what the frame knows.
        """
        result = self._run(["nmcli", "-t", "-f", "NAME,TYPE,DEVICE", "connection", "show"])
        if result.returncode != 0:
            return []
        # a profile counts as in use when the device it is bound to is connected
        active = {
            parts[3] for parts in self._device_rows() if len(parts) == 4 and parts[2] == "connected"
        }
        connections: list[dict[str, object]] = []
        for line in result.stdout.splitlines():
            parts = line.split(":", 2)
            if len(parts) != 3 or parts[1] != "802-11-wireless":
                continue
            name = _unescape(parts[0])
            connections.append({"name": name, "active": name in active})
        connections.sort(key=lambda item: (not item["active"], str(item["name"]).lower()))
        return connections

    def _device_rows(self) -> list[list[str]]:
        result = self._run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"])
        if result.returncode != 0:
            return []
        return [line.split(":", 3) for line in result.stdout.splitlines() if line]

    # -- read-only (the unprivileged user may do these) --------------------

    def status(self) -> dict[str, object]:
        """The current connection: whether it is up, its SSID, and the IPv4."""
        connected = False
        ssid: str | None = None
        for parts in self._device_rows():
            if len(parts) == 4 and parts[0] == self._interface and parts[1] == "wifi":
                connected = parts[2] == "connected"
                ssid = _unescape(parts[3]) if connected else None
        return {"connected": connected, "ssid": ssid, "ip": self._ipv4()}

    def _ipv4(self) -> str | None:
        result = self._run(["nmcli", "-g", "IP4.ADDRESS", "device", "show", self._interface])
        if result.returncode != 0:
            return None
        for line in result.stdout.splitlines():
            line = line.strip()
            if line:
                return line.split("/", 1)[0]
        return None

    def scan(self, *, rescan: bool = False) -> list[dict[str, object]]:
        """The networks in range, strongest first: ``{ssid, signal, security}``.

        ``security`` is nmcli's security field -- "" for an open network, else
        e.g. "WPA2" -- so the UI knows whether connecting needs a passphrase.

        ``rescan`` asks the radio for a fresh scan and then samples the result
        several times. Without it ``nmcli device wifi list`` returns Network-
        Manager's *cached* scan, which can be a minute or more old. The samples
        are unioned because a single pass over the channels does not hear every
        network: measured on the frame, the same scan reported two networks at
        one moment and three thirty seconds later.

        The request goes through the root helper: nmcli refuses a rescan from an
        unprivileged caller outright (``not authorized``), so asking directly only
        ever redrew the cached list -- exactly the symptom the rescan button had.
        """
        if rescan:
            self._helper(["sudo", "-n", WIFI_HELPER, "rescan"], "")
        best: dict[str, tuple[int, str]] = {}
        for _ in range(RESCAN_SAMPLES if rescan else 1):
            self._merge_scan(best, self._list())
            if rescan:
                time.sleep(RESCAN_INTERVAL)
        return [
            {"ssid": ssid, "signal": strength, "security": security}
            for ssid, (strength, security) in sorted(best.items(), key=lambda kv: -kv[1][0])
        ]

    def _list(self) -> str:
        result = self._run(["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list"])
        return result.stdout if result.returncode == 0 else ""

    def _merge_scan(self, best: dict[str, tuple[int, str]], output: str) -> None:
        for line in output.splitlines():
            line = line.strip()
            if not line:
                continue
            # SIGNAL and SECURITY never contain a colon, so peel them off the
            # right; an SSID with escaped colons (\\:) then survives intact.
            # rpartition yields (head, sep, tail) -- the tail is the rightmost
            # field, so SECURITY is the first tail and SIGNAL the second, and
            # what is left over (the head) is the SSID.
            rest, _, security = line.rpartition(":")
            ssid, _, signal = rest.rpartition(":")
            ssid = _unescape(ssid)
            if not ssid:
                continue
            try:
                strength = int(signal)
            except ValueError:
                strength = 0
            # nmcli lists a network once per band; keep the strongest entry.
            if ssid not in best or strength > best[ssid][0]:
                best[ssid] = (strength, security)

    # -- privileged (through the root helper) ------------------------------

    def connect(self, ssid: str, password: str, security: str = "") -> None:
        """Connect to ``ssid``; an empty ``password`` connects to an open network.

        Runs the root helper with the passphrase on its stdin. ``security`` is the
        scanned network's nmcli ``SECURITY`` field, which decides the key
        management the profile gets. Raises :class:`WifiError` when nmcli refuses
        (wrong passphrase, out of range).
        """
        if not ssid:
            raise WifiError("no SSID given")
        result = self._helper(["sudo", "-n", WIFI_HELPER, "connect", ssid, security], password)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            logger.warning("Wi-Fi connect to %r failed: %s", ssid, detail)
            raise WifiError(detail or f"connect failed (exit {result.returncode})")
