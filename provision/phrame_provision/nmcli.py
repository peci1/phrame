"""NetworkManager (``nmcli``) operations for provisioning.

Every action builds an exact ``nmcli`` argv and runs it through an injectable
runner, so the commands are unit-tested on the host with recorded argv and
only their effect needs the frame (ADR 0005). The module knows nothing about
the state machine; :mod:`~.ops` wires it together.

Access point: the AP comes up as a plain-WPA2, manual-IP profile (PMF off, so
the beacon never advertises a WPA3 capability the AP cannot fulfil). Network-
Manager's shared mode is deliberately *not* used: its built-in dnsmasq cannot
be made to hijack DNS -- it ignores /etc/dnsmasq.conf and refuses every query
when there is no upstream -- so the captive portal was never detected by
phones. Instead the AP takes the static address 10.42.0.1 (what the portal
listens on) and this module runs its own dnsmasq for the AP's DHCP and DNS,
hijacking every name to the portal (see :meth:`Nmcli.raise_ap`). The profile
is named ``Hotspot``; tearing it down deletes the profile and stops the
dnsmasq, so a leftover hotspot can never autoconnect on a later boot.
"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable, Iterable
from pathlib import Path

logger = logging.getLogger(__name__)

# The runner seam: takes an argv, returns a completed process. Tests inject a
# recorder; production uses the default runner below.
Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]

# The device type nmcli reports for the Wi-Fi radio, and the name of the
# access point's own profile (created by ap_add_argv); the AP is excluded from
# "network ready" and "is a network configured" because it is not a network
# the frame can use.
WIFI_TYPE = "wifi"
HOTSPOT_NAME = "Hotspot"
# The *profile* type of a saved Wi-Fi connection (``connection show``), as
# opposed to the device type above. Only Wi-Fi counts for "is a network
# configured": a base image ships a "Wired connection 1" ethernet profile even
# with nothing plugged in, and counting it would suppress the first-boot AP.
WIFI_PROFILE_TYPE = "802-11-wireless"
# The access point's own address: a static address on the AP profile (not
# NetworkManager's shared mode -- see the module docstring), the address the
# captive portal listens on, and the DNS server the AP hands its clients.
AP_ADDRESS = "10.42.0.1"
# The DHCP pool the AP's dnsmasq serves (the range NM's shared mode uses).
DHCP_RANGE = "10.42.0.10,10.42.0.254,255.255.255.0,1h"
# Where the AP's dnsmasq config is written; the same path is the pattern that
# finds (and stops) the process, so a stale server can never outlive teardown.
HOTSPOT_DNS_CONF = "/run/phrame-hotspot-dnsmasq.conf"


def default_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


# --------------------------------------------------------------------- argv


def devices_argv() -> list[str]:
    # The device view reports the real association state ("connected");
    # "connection show --active" reports "activated" for everything, which
    # cannot tell an association from a mere profile activation (verified on
    # the frame, nmcli 1.52).
    return ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"]


def connections_argv() -> list[str]:
    # The saved connection profiles (whether or not they are active): this is
    # what "is a network *configured*" asks about, as opposed to the device
    # view's "is it *connected* right now".
    return ["nmcli", "-t", "-f", "TYPE,NAME", "connection", "show"]


def connection_uuid_type_argv() -> list[str]:
    # UUID + type of every saved connection. `connection delete` takes the
    # UUID, and the type picks out the Wi-Fi profiles whose SSID connect_wifi
    # has to check (a stale profile for the same SSID breaks the connect).
    return ["nmcli", "-t", "-f", "UUID,TYPE", "connection", "show"]


def profile_ssid_argv(uuid: str) -> list[str]:
    # One profile's SSID, raw (-g): the very field `device wifi connect`
    # matches on, and so what a stale profile has to be identified by.
    return ["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", uuid]


def ap_add_argv(interface: str, ssid: str, password: str) -> list[str]:
    # A manual-IP access point (raise_ap explains why not shared mode): mode
    # ap, the static AP address, and PMF off so the beacon advertises plain
    # WPA2 -- a WPA3-SAE capability wpa_supplicant would otherwise advertise
    # is never fulfilled, and clients that trust it build a profile that never
    # authenticates against this AP.
    return [
        "nmcli",
        "connection",
        "add",
        "type",
        "wifi",
        "ifname",
        interface,
        "con-name",
        HOTSPOT_NAME,
        "ssid",
        ssid,
        "mode",
        "ap",
        "ipv4.method",
        "manual",
        "ipv4.addresses",
        f"{AP_ADDRESS}/24",
        "ipv6.method",
        "ignore",
        "wifi-sec.key-mgmt",
        "wpa-psk",
        "wifi-sec.psk",
        password,
        "wifi-sec.pmf",
        "1",
    ]


def hotspot_dnsmasq_config(interface: str) -> str:
    # The AP's DHCP + DNS server. ``address=/#/`` hijacks every name to the
    # portal -- that is what makes phones detect the captive portal: their
    # connectivity probes (captive.apple.com, connectivitycheck.gstatic.com,
    # ...) resolve to the portal instead of failing for lack of an upstream.
    # ``bind-interfaces`` keeps dnsmasq on the AP address only, so it never
    # collides with a resolver already listening on the frame.
    return (
        f"interface={interface}\n"
        "bind-interfaces\n"
        "no-resolv\n"
        f"dhcp-range={DHCP_RANGE}\n"
        f"dhcp-option=3,{AP_ADDRESS}\n"
        f"dhcp-option=6,{AP_ADDRESS}\n"
        f"address=/#/{AP_ADDRESS}\n"
    )


def hotspot_down_argv() -> list[str]:
    return ["nmcli", "connection", "down", HOTSPOT_NAME]


def hotspot_delete_argv() -> list[str]:
    return ["nmcli", "connection", "delete", HOTSPOT_NAME]


def hotspot_up_argv() -> list[str]:
    return ["nmcli", "connection", "up", HOTSPOT_NAME]


def connect_argv(interface: str, ssid: str, password: str | None) -> list[str]:
    argv = ["nmcli", "device", "wifi", "connect", ssid]
    if password:
        argv += ["password", password]
    return argv + ["ifname", interface]


def wifi_list_argv() -> list[str]:
    return ["nmcli", "-t", "-f", "SSID", "device", "wifi", "list"]


def device_show_argv(interface: str) -> list[str]:
    return ["nmcli", "-g", "IP4.ADDRESS", "device", "show", interface]


# ------------------------------------------------------------------- parsing


def unescape(value: str) -> str:
    """Undo nmcli's ``-t`` escaping (``\\:`` and ``\\\\``) in a field."""
    return value.replace("\\\\", "\x00").replace("\\:", ":").replace("\x00", "\\")


def parse_devices(stdout: str) -> list[tuple[str, str, str, str]]:
    """Parse ``-t -f DEVICE,TYPE,STATE,CONNECTION`` output into rows.

    DEVICE, TYPE and STATE never contain colons; CONNECTION is everything
    after the third colon, unescaped (an SSID's escaped colons stay escaped,
    which only matters for exact name comparisons -- "Hotspot" has none).
    """
    rows: list[tuple[str, str, str, str]] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(":", 3)
        if len(parts) == 4:
            rows.append((parts[0], parts[1], parts[2], unescape(parts[3])))
    return rows


def is_network_ready(rows: Iterable[tuple[str, str, str, str]]) -> bool:
    """True when the Wi-Fi device is associated to a network other than the AP."""
    return any(
        kind == WIFI_TYPE and state == "connected" and connection != HOTSPOT_NAME
        for _device, kind, state, connection in rows
    )


def parse_connections(stdout: str) -> list[tuple[str, str]]:
    """Parse ``-t -f TYPE,NAME`` connection output into ``(type, name)`` rows.

    The profile type never contains a colon; the name (a Wi-Fi profile's SSID)
    is everything after the first colon, unescaped.
    """
    rows: list[tuple[str, str]] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        kind, _, name = line.partition(":")
        if kind:
            rows.append((kind, unescape(name)))
    return rows


def parse_uuid_types(stdout: str) -> list[tuple[str, str]]:
    """Parse ``-t -f UUID,TYPE`` output into ``(uuid, type)`` rows.

    Neither a UUID nor a connection type contains a colon, so the first one
    separates the two; no unescaping is needed.
    """
    rows: list[tuple[str, str]] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        uuid, _, kind = line.partition(":")
        if uuid:
            rows.append((uuid, kind))
    return rows


def is_wifi_configured(rows: Iterable[tuple[str, str]]) -> bool:
    """True when at least one Wi-Fi profile is saved (other than the AP).

    This is the "is a network *configured* at all" question that gates the
    automatic access point: a configured-but-currently-unreachable network
    must not raise an AP (the owner re-provisions with the Wifi key), while a
    factory-fresh frame with no Wi-Fi profile must.
    """
    return any(kind == WIFI_PROFILE_TYPE and name != HOTSPOT_NAME for kind, name in rows)


def parse_first_ipv4(stdout: str) -> str | None:
    """The first IPv4 address (without the prefix length) from ``-g`` output."""
    for line in stdout.splitlines():
        line = line.strip()
        if line:
            return line.split("/", 1)[0]
    return None


def parse_ssids(stdout: str) -> list[str]:
    """Unique, non-empty SSIDs from ``-t -f SSID`` output, in scan order."""
    seen: dict[str, None] = {}
    for line in stdout.splitlines():
        ssid = unescape(line.strip())
        if ssid:
            seen.setdefault(ssid, None)
    return list(seen)


class NmcliError(RuntimeError):
    """An nmcli command that must succeed, did not."""


class Nmcli:
    """The ``nmcli`` operations provisioning needs, with an injectable runner."""

    def __init__(
        self,
        *,
        runner: Runner = default_runner,
        interface: str = "wlan0",
        hotspot_dns_conf: str = HOTSPOT_DNS_CONF,
    ):
        self._run = runner
        self._interface = interface
        # Where the AP's dnsmasq config lives; injectable so a test can point
        # it at a temporary path (production uses /run, wiped on reboot).
        self._hotspot_dns_conf = hotspot_dns_conf

    def network_ready(self) -> bool:
        """True when a Wi-Fi network is configured and connected.

        A leftover provisioning hotspot does not count -- it is not a network
        the frame can use.
        """
        try:
            result = self._run(devices_argv())
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("nmcli device query failed: %s", error)
            return False
        if result.returncode != 0:
            logger.warning(
                "nmcli device query exited %d: %s",
                result.returncode,
                result.stderr.strip(),
            )
            return False
        return is_network_ready(parse_devices(result.stdout))

    def wifi_configured(self) -> bool:
        """True when at least one Wi-Fi network is saved as a connection profile.

        Whether it is currently reachable is irrelevant: this answers "has the
        frame ever been given a Wi-Fi network", which is what the automatic
        access point keys off (a fresh frame has no profile; a configured one
        always has, even with the router down).
        """
        try:
            result = self._run(connections_argv())
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("nmcli connection query failed: %s", error)
            return False
        if result.returncode != 0:
            logger.warning(
                "nmcli connection query exited %d: %s",
                result.returncode,
                result.stderr.strip(),
            )
            return False
        return is_wifi_configured(parse_connections(result.stdout))

    def raise_ap(self, ssid: str, password: str) -> None:
        """Bring up the access point: plain WPA2, static IP, our own DHCP + DNS.

        A stale ``Hotspot`` profile from an earlier run is removed first so
        the add never fails on "profile already exists" and the new password
        always takes effect.

        The AP is a manual-IP profile, *not* NetworkManager's shared mode:
        shared mode runs NM's own dnsmasq, and that dnsmasq cannot be made to
        hijack DNS (it ignores /etc/dnsmasq.conf and refuses every query when
        there is no upstream), so the captive portal was never detected by
        phones -- they saw "no internet" and fell back to mobile data. With a
        static address the AP leaves shared mode behind, and this module runs
        its own dnsmasq (``_start_hotspot_dhcp_dns``) that hands out addresses
        and resolves every name to the portal.

        PMF is off (set in the profile) so the beacon advertises plain WPA2.
        Left at NetworkManager's default, wpa_supplicant advertises a WPA3
        capability it does not fulfil; clients whose NetworkManager trusts
        that advertisement (reproduced with NM 1.22) build a WPA3-SAE profile
        that never authenticates against this AP, so the access point looks
        broken to exactly the devices that need to provision the frame.
        """
        # A stale DHCP/DNS server from an earlier session (a failed connect
        # re-raises the AP without the session having torn anything down) still
        # holds 10.42.0.1, and the new one fails to bind -- "Address already in
        # use". Stop it first; the same pattern finds it at teardown.
        self._stop_hotspot_dhcp_dns()
        self._best_effort(hotspot_down_argv())
        self._best_effort(hotspot_delete_argv())
        self._run_required(ap_add_argv(self._interface, ssid, password), "raise the access point")
        self._run_required(hotspot_up_argv(), "activate the access point")
        self._start_hotspot_dhcp_dns()

    def teardown_ap(self) -> None:
        """Stop the AP's DHCP/DNS server and remove its profile.

        Best effort: after a successful home-Wi-Fi connect the hotspot is
        already inactive, and down/delete on an absent profile only errors.
        """
        self._stop_hotspot_dhcp_dns()
        self._best_effort(hotspot_down_argv())
        self._best_effort(hotspot_delete_argv())

    def _start_hotspot_dhcp_dns(self) -> None:
        # The AP's only DHCP + DNS (shared mode is off). dnsmasq daemonises,
        # so the command returns at once; the config path doubles as the
        # pattern that finds the process at teardown.
        Path(self._hotspot_dns_conf).write_text(
            hotspot_dnsmasq_config(self._interface), encoding="utf-8"
        )
        self._run_required(
            ["dnsmasq", f"--conf-file={self._hotspot_dns_conf}"],
            "start the access point's DHCP/DNS server",
        )

    def _stop_hotspot_dhcp_dns(self) -> None:
        self._best_effort(["pkill", "-f", self._hotspot_dns_conf])

    def connect_wifi(self, ssid: str, password: str | None) -> bool:
        """Connect to ``ssid``; True on success, False on any failure.

        A stale profile for the same SSID is removed first. ``device wifi
        connect`` *updates* an existing profile in place, and that update
        fails on the netplan-generated ones -- "key-mgmt: property is missing"
        -- so a network the frame already has a profile for could never be
        (re-)connected through the portal. Removing the stale profile makes the
        connect create a clean one; the lookup is best effort, so a failure
        there just leaves the connect to behave exactly as before.

        A failed attempt drops the access point (NetworkManager switches the
        radio away from AP mode), so the caller is expected to raise it again
        before serving the portal for another attempt.
        """
        for uuid in self._stale_profile_uuids(ssid):
            logger.info("removing the stale profile %s for %r", uuid, ssid)
            self._best_effort(["nmcli", "connection", "delete", uuid])
        try:
            result = self._run(connect_argv(self._interface, ssid, password))
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("nmcli connect failed: %s", error)
            return False
        if result.returncode != 0:
            logger.warning(
                "nmcli connect to %r failed (exit %d): %s",
                ssid,
                result.returncode,
                result.stderr.strip(),
            )
            return False
        return True

    def _stale_profile_uuids(self, ssid: str) -> list[str]:
        """UUIDs of saved Wi-Fi profiles whose SSID is ``ssid``.

        Empty when the lookup fails or nothing matches -- the connect then
        proceeds exactly as it did before, so a failed lookup can never make
        things worse.
        """
        try:
            result = self._run(connection_uuid_type_argv())
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("nmcli connection query failed: %s", error)
            return []
        if result.returncode != 0:
            return []
        uuids: list[str] = []
        for uuid, kind in parse_uuid_types(result.stdout):
            if kind == WIFI_PROFILE_TYPE and self._profile_ssid(uuid) == ssid:
                uuids.append(uuid)
        return uuids

    def _profile_ssid(self, uuid: str) -> str | None:
        """The SSID one saved profile carries, or ``None`` when it cannot be read."""
        try:
            result = self._run(profile_ssid_argv(uuid))
        except (OSError, subprocess.SubprocessError):
            return None
        if result.returncode != 0:
            return None
        return result.stdout.strip()

    def scan(self) -> list[str]:
        """The SSIDs visible to the frame; empty when the scan fails.

        The portal offers these as suggestions; the owner can always type the
        SSID by hand, so a failed scan only costs convenience.
        """
        try:
            result = self._run(wifi_list_argv())
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("nmcli scan failed: %s", error)
            return []
        if result.returncode != 0:
            logger.warning("nmcli scan exited %d", result.returncode)
            return []
        return parse_ssids(result.stdout)

    def lan_ip(self) -> str | None:
        """The frame's IPv4 address on the interface, None when there is none."""
        try:
            result = self._run(device_show_argv(self._interface))
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("nmcli device query failed: %s", error)
            return None
        if result.returncode != 0:
            return None
        return parse_first_ipv4(result.stdout)

    def _best_effort(self, argv: list[str]) -> None:
        try:
            result = self._run(argv)
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("nmcli %s failed: %s", " ".join(argv[1:]), error)
            return
        if result.returncode != 0:
            logger.debug(
                "nmcli %s exited %d: %s",
                " ".join(argv[1:]),
                result.returncode,
                result.stderr.strip(),
            )

    def _run_required(self, argv: list[str], what: str) -> None:
        """Run an nmcli command that must succeed, raising NmcliError otherwise."""
        try:
            result = self._run(argv)
        except (OSError, subprocess.SubprocessError) as error:
            raise NmcliError(f"could not {what}: {error}") from error
        if result.returncode != 0:
            raise NmcliError(f"could not {what}: {result.stderr.strip()}")
