"""nmcli command builders, parsers and the Nmcli seam (provision/phrame_provision).

The exact-argv checks pin the commands the frame runs; the behavior checks run
the class against a recorded runner, so only the effect needs the hardware.
"""

from __future__ import annotations

import subprocess

import pytest

from provision.phrame_provision import nmcli as mod
from provision.phrame_provision.nmcli import Nmcli, NmcliError


def completed(
    stdout: str = "", returncode: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["nmcli"], returncode=returncode, stdout=stdout, stderr=stderr
    )


class Recorder:
    """A runner that records argv and replays scripted results."""

    def __init__(
        self, results: dict[str, subprocess.CompletedProcess[str] | Exception] | None = None
    ):
        self.calls: list[list[str]] = []
        self._results = results or {}

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        key = " ".join(argv)
        for pattern, result in self._results.items():
            if key.startswith(pattern):
                if isinstance(result, Exception):
                    raise result
                return result
        return completed()


class TestArgv:
    def test_devices(self) -> None:
        assert mod.devices_argv() == [
            "nmcli",
            "-t",
            "-f",
            "DEVICE,TYPE,STATE,CONNECTION",
            "device",
        ]

    def test_ap_add(self) -> None:
        # A manual-IP access point (not NM shared mode), PMF off -- raise_ap
        # explains why: shared mode's dnsmasq cannot hijack DNS, so the AP
        # takes a static address and this module serves DHCP + DNS itself.
        assert mod.ap_add_argv("wlan0", "phrame-setup", "secret123") == [
            "nmcli",
            "connection",
            "add",
            "type",
            "wifi",
            "ifname",
            "wlan0",
            "con-name",
            "Hotspot",
            "ssid",
            "phrame-setup",
            "mode",
            "ap",
            "ipv4.method",
            "manual",
            "ipv4.addresses",
            "10.42.0.1/24",
            "ipv6.method",
            "ignore",
            "wifi-sec.key-mgmt",
            "wpa-psk",
            "wifi-sec.psk",
            "secret123",
            "wifi-sec.pmf",
            "1",
        ]

    def test_hotspot_dnsmasq_config_hijacks_dns(self) -> None:
        # The AP's DHCP + DNS server: every name resolves to the portal, which
        # is what makes phones detect the captive portal instead of seeing "no
        # internet" (see hotspot_dnsmasq_config).
        config = mod.hotspot_dnsmasq_config("wlan0")
        assert "interface=wlan0" in config
        assert "bind-interfaces" in config
        assert "dhcp-range=10.42.0.10,10.42.0.254,255.255.255.0,1h" in config
        assert "dhcp-option=3,10.42.0.1" in config
        assert "dhcp-option=6,10.42.0.1" in config
        assert "address=/#/10.42.0.1" in config

    def test_hotspot_down_delete_up_target_the_profile(self) -> None:
        assert mod.hotspot_down_argv() == ["nmcli", "connection", "down", "Hotspot"]
        assert mod.hotspot_delete_argv() == ["nmcli", "connection", "delete", "Hotspot"]
        assert mod.hotspot_up_argv() == ["nmcli", "connection", "up", "Hotspot"]

    def test_connect_with_password(self) -> None:
        assert mod.connect_argv("wlan0", "home", "pw") == [
            "nmcli",
            "device",
            "wifi",
            "connect",
            "home",
            "password",
            "pw",
            "ifname",
            "wlan0",
        ]

    def test_connect_without_password(self) -> None:
        assert mod.connect_argv("wlan0", "open-net", None) == [
            "nmcli",
            "device",
            "wifi",
            "connect",
            "open-net",
            "ifname",
            "wlan0",
        ]

    def test_wifi_list_and_device_show(self) -> None:
        assert mod.wifi_list_argv() == ["nmcli", "-t", "-f", "SSID", "device", "wifi", "list"]
        assert mod.device_show_argv("wlan0") == [
            "nmcli",
            "-g",
            "IP4.ADDRESS",
            "device",
            "show",
            "wlan0",
        ]

    def test_connections(self) -> None:
        # The saved-profile view: what "is a network *configured*" asks about.
        assert mod.connections_argv() == [
            "nmcli",
            "-t",
            "-f",
            "TYPE,NAME",
            "connection",
            "show",
        ]

    def test_connection_uuid_type_and_profile_ssid(self) -> None:
        # connect_wifi's stale-profile lookup: the UUID list (delete takes the
        # UUID) and one profile's SSID (the field `device wifi connect` matches).
        assert mod.connection_uuid_type_argv() == [
            "nmcli",
            "-t",
            "-f",
            "UUID,TYPE",
            "connection",
            "show",
        ]
        assert mod.profile_ssid_argv("uuid-1") == [
            "nmcli",
            "-g",
            "802-11-wireless.ssid",
            "connection",
            "show",
            "uuid-1",
        ]


class TestParsing:
    # The verbatim output of the frame (nmcli 1.52), including the netplan
    # profile name with its space: this is the format the parser must keep.
    FRAME_OUTPUT = (
        "wlan0:wifi:connected:netplan-wlan0-Peciho sit\n"
        "lo:loopback:connected (externally):lo\n"
        "p2p-dev-wlan0:wifi-p2p:disconnected:\n"
    )

    def test_device_rows(self) -> None:
        assert mod.parse_devices(self.FRAME_OUTPUT) == [
            ("wlan0", "wifi", "connected", "netplan-wlan0-Peciho sit"),
            ("lo", "loopback", "connected (externally)", "lo"),
            ("p2p-dev-wlan0", "wifi-p2p", "disconnected", ""),
        ]

    def test_devices_unescape_colons_in_connection(self) -> None:
        rows = mod.parse_devices("wlan0:wifi:connected:My\\:Net\n")
        assert rows == [("wlan0", "wifi", "connected", "My:Net")]

    def test_network_ready_true_for_the_frame_output(self) -> None:
        assert mod.is_network_ready(mod.parse_devices(self.FRAME_OUTPUT))

    def test_network_ready_ignores_the_hotspot(self) -> None:
        rows = [("wlan0", "wifi", "connected", "Hotspot")]
        assert not mod.is_network_ready(rows)

    def test_network_ready_ignores_other_types_and_states(self) -> None:
        assert not mod.is_network_ready([])
        assert not mod.is_network_ready([("wlan0", "wifi", "unavailable", "Home")])
        assert not mod.is_network_ready([("eth0", "ethernet", "connected", "wired")])

    def test_first_ipv4(self) -> None:
        assert mod.parse_first_ipv4("192.168.1.50/24\n") == "192.168.1.50"
        assert mod.parse_first_ipv4("") is None

    def test_ssids_unique_and_unescaped(self) -> None:
        out = "Home\nHome\nCaf\\:e\n\nGuest\n"
        assert mod.parse_ssids(out) == ["Home", "Caf:e", "Guest"]

    # The verbatim output of `nmcli -t -f TYPE,NAME connection show` on a frame
    # that has a saved Wi-Fi network, the base image's ethernet profile, and
    # the leftover access-point profile.
    CONNECTIONS_OUTPUT = (
        "802-11-wireless:netplan-wlan0-Peciho sit\n"
        "ethernet:Wired connection 1\n"
        "loopback:Loopback\n"
        "802-11-wireless:Hotspot\n"
    )

    def test_connection_rows(self) -> None:
        assert mod.parse_connections(self.CONNECTIONS_OUTPUT) == [
            ("802-11-wireless", "netplan-wlan0-Peciho sit"),
            ("ethernet", "Wired connection 1"),
            ("loopback", "Loopback"),
            ("802-11-wireless", "Hotspot"),
        ]

    def test_connections_unescape_colons_in_name(self) -> None:
        rows = mod.parse_connections("802-11-wireless:My\\:Net\n")
        assert rows == [("802-11-wireless", "My:Net")]

    def test_uuid_type_rows(self) -> None:
        # neither field carries a colon, so the first one separates them
        out = "uuid-1:802-11-wireless\nuuid-2:loopback\n\n"
        assert mod.parse_uuid_types(out) == [
            ("uuid-1", "802-11-wireless"),
            ("uuid-2", "loopback"),
        ]

    def test_wifi_configured_true_for_a_saved_profile(self) -> None:
        assert mod.is_wifi_configured(mod.parse_connections(self.CONNECTIONS_OUTPUT))

    def test_wifi_configured_ignores_the_hotspot_only(self) -> None:
        # A frame whose only saved Wi-Fi profile is the access point is still
        # unprovisioned: it must raise an AP.
        rows = [("802-11-wireless", "Hotspot"), ("ethernet", "Wired connection 1")]
        assert not mod.is_wifi_configured(rows)

    def test_wifi_configured_false_for_a_fresh_frame(self) -> None:
        # The base image's default ethernet profile does not count: nothing is
        # configured wirelessly, so the first boot must raise an AP.
        rows = [("ethernet", "Wired connection 1"), ("loopback", "Loopback")]
        assert not mod.is_wifi_configured(rows)
        assert not mod.is_wifi_configured([])


class TestNmcli:
    def test_network_ready_true(self) -> None:
        rec = Recorder(
            {
                "nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device": completed(
                    "wlan0:wifi:connected:Home\n"
                )
            }
        )
        assert Nmcli(runner=rec).network_ready()

    def test_network_ready_false_when_only_hotspot(self) -> None:
        rec = Recorder(
            {
                "nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device": completed(
                    "wlan0:wifi:connected:Hotspot\n"
                )
            }
        )
        assert not Nmcli(runner=rec).network_ready()

    def test_network_ready_false_on_query_failure(self) -> None:
        rec = Recorder({"nmcli -t": completed(returncode=1, stderr="nmcli: not running")})
        assert not Nmcli(runner=rec).network_ready()

    def test_network_ready_false_on_runner_error(self) -> None:
        rec = Recorder({"nmcli -t": OSError("boom")})
        assert not Nmcli(runner=rec).network_ready()

    def test_wifi_configured_true(self) -> None:
        rec = Recorder(
            {
                "nmcli -t -f TYPE,NAME connection show": completed(
                    "802-11-wireless:Home\nethernet:Wired connection 1\n"
                )
            }
        )
        assert Nmcli(runner=rec).wifi_configured()
        assert rec.calls == [mod.connections_argv()]

    def test_wifi_configured_false_on_a_fresh_frame(self) -> None:
        rec = Recorder(
            {
                "nmcli -t -f TYPE,NAME connection show": completed(
                    "ethernet:Wired connection 1\nloopback:Loopback\n"
                )
            }
        )
        assert not Nmcli(runner=rec).wifi_configured()

    def test_wifi_configured_false_on_query_failure(self) -> None:
        rec = Recorder({"nmcli -t -f TYPE,NAME": completed(returncode=1, stderr="nm gone")})
        assert not Nmcli(runner=rec).wifi_configured()

    def test_wifi_configured_false_on_runner_error(self) -> None:
        rec = Recorder({"nmcli -t -f TYPE,NAME": OSError("boom")})
        assert not Nmcli(runner=rec).wifi_configured()

    def test_raise_ap_clears_a_stale_profile_and_starts_dns(self, tmp_path) -> None:
        # A stale DHCP/DNS server from an earlier session goes first (it still
        # holds 10.42.0.1 and the new one would fail to bind -- "Address
        # already in use"), then the stale profile (so the add never fails on
        # "already exists"), the manual-IP AP is created and activated, and this
        # module's dnsmasq -- not NetworkManager's shared mode -- serves
        # DHCP + DNS.
        rec = Recorder()
        conf = tmp_path / "dnsmasq.conf"
        Nmcli(runner=rec, hotspot_dns_conf=str(conf)).raise_ap("phrame-setup", "secret123")
        assert rec.calls == [
            ["pkill", "-f", str(conf)],
            mod.hotspot_down_argv(),
            mod.hotspot_delete_argv(),
            mod.ap_add_argv("wlan0", "phrame-setup", "secret123"),
            mod.hotspot_up_argv(),
            ["dnsmasq", f"--conf-file={conf}"],
        ]
        # the config handed to dnsmasq hijacks every name to the portal
        assert "address=/#/10.42.0.1" in conf.read_text()

    def test_raise_ap_stops_a_stale_dns_server_before_re_raising(self, tmp_path) -> None:
        # The failed-connect retry (ops.connect_wifi re-raises the AP without
        # the session having torn anything down) left the old dnsmasq holding
        # 10.42.0.1; the re-raise must stop it first or the new one fails to
        # bind -- "Address already in use" (the frame's 2026-12-31 finding).
        rec = Recorder()
        conf = tmp_path / "dnsmasq.conf"
        nm = Nmcli(runner=rec, hotspot_dns_conf=str(conf))
        nm.raise_ap("phrame-setup", "secret123")  # first session
        rec.calls.clear()
        nm.raise_ap("phrame-setup", "secret123")  # the retry
        assert rec.calls[0] == ["pkill", "-f", str(conf)]

    def test_raise_ap_add_failure_raises(self) -> None:
        rec = Recorder({"nmcli connection add": completed(returncode=1, stderr="no wifi device")})
        with pytest.raises(NmcliError, match="no wifi device"):
            Nmcli(runner=rec).raise_ap("phrame-setup", "secret123")

    def test_teardown_ap_stops_dns_and_removes_the_profile(self) -> None:
        # Best effort throughout: the dnsmasq stop, the down and the delete each
        # only error when the AP is already gone (a successful home-Wi-Fi
        # connect took it down), and none of that may raise.
        rec = Recorder(
            {
                "pkill": completed(returncode=1, stderr="no process"),
                "nmcli connection down": completed(returncode=1, stderr="not active"),
                "nmcli connection delete": completed(returncode=1, stderr="no such connection"),
            }
        )
        conf = "/run/phrame-hotspot-dnsmasq-test.conf"
        Nmcli(runner=rec, hotspot_dns_conf=conf).teardown_ap()  # must not raise
        assert rec.calls == [
            ["pkill", "-f", conf],
            mod.hotspot_down_argv(),
            mod.hotspot_delete_argv(),
        ]

    def test_connect_wifi_success(self) -> None:
        # the stale-profile lookup runs first (it finds nothing here), then the
        # connect itself
        rec = Recorder()
        assert Nmcli(runner=rec).connect_wifi("home", "pw")
        assert rec.calls == [
            mod.connection_uuid_type_argv(),
            mod.connect_argv("wlan0", "home", "pw"),
        ]

    def test_connect_wifi_removes_a_stale_profile(self) -> None:
        # A profile for the same SSID would make `device wifi connect` *update*
        # it in place, which fails on netplan-generated profiles ("key-mgmt:
        # property is missing"); the stale one must be removed first so the
        # connect creates a clean profile. Only the matching SSID is touched.
        rec = Recorder(
            {
                "nmcli -t -f UUID,TYPE connection show": completed(
                    "uuid-netplan:802-11-wireless\nuuid-other:802-11-wireless\nuuid-lo:loopback\n"
                ),
                "nmcli -g 802-11-wireless.ssid connection show uuid-netplan": completed("home\n"),
                "nmcli -g 802-11-wireless.ssid connection show uuid-other": completed("work\n"),
            }
        )
        assert Nmcli(runner=rec).connect_wifi("home", "pw")
        assert rec.calls == [
            mod.connection_uuid_type_argv(),
            mod.profile_ssid_argv("uuid-netplan"),
            mod.profile_ssid_argv("uuid-other"),
            ["nmcli", "connection", "delete", "uuid-netplan"],
            mod.connect_argv("wlan0", "home", "pw"),
        ]

    def test_connect_wifi_without_a_stale_profile_connects_directly(self) -> None:
        # no profile carries this SSID: nothing is removed, the connect just runs
        rec = Recorder(
            {
                "nmcli -t -f UUID,TYPE connection show": completed("uuid-other:802-11-wireless\n"),
                "nmcli -g 802-11-wireless.ssid connection show uuid-other": completed("work\n"),
            }
        )
        assert Nmcli(runner=rec).connect_wifi("home", "pw")
        assert rec.calls == [
            mod.connection_uuid_type_argv(),
            mod.profile_ssid_argv("uuid-other"),
            mod.connect_argv("wlan0", "home", "pw"),
        ]

    def test_connect_wifi_stale_lookup_failure_still_connects(self) -> None:
        # a failed lookup must never make things worse: the connect proceeds
        # exactly as it did before
        rec = Recorder({"nmcli -t -f UUID,TYPE": completed(returncode=1, stderr="nm gone")})
        assert Nmcli(runner=rec).connect_wifi("home", "pw")
        assert rec.calls == [
            mod.connection_uuid_type_argv(),
            mod.connect_argv("wlan0", "home", "pw"),
        ]

    def test_connect_wifi_failure(self) -> None:
        rec = Recorder(
            {"nmcli device wifi connect": completed(returncode=1, stderr="unknown SSID")}
        )
        assert not Nmcli(runner=rec).connect_wifi("nope", "pw")

    def test_connect_wifi_treats_timeout_as_failure(self) -> None:
        rec = Recorder(
            {"nmcli device wifi connect": subprocess.TimeoutExpired(cmd="nmcli", timeout=90)}
        )
        assert not Nmcli(runner=rec).connect_wifi("home", "pw")

    def test_scan_returns_listed_ssids(self) -> None:
        rec = Recorder({"nmcli -t -f SSID": completed("Home\nGuest\n")})
        assert Nmcli(runner=rec).scan() == ["Home", "Guest"]

    def test_scan_failure_is_empty(self) -> None:
        rec = Recorder({"nmcli -t -f SSID": completed(returncode=1)})
        assert Nmcli(runner=rec).scan() == []

    def test_lan_ip(self) -> None:
        rec = Recorder({"nmcli -g IP4.ADDRESS": completed("192.168.1.50/24\n")})
        assert Nmcli(runner=rec).lan_ip() == "192.168.1.50"

    def test_lan_ip_none_when_absent(self) -> None:
        rec = Recorder({"nmcli -g IP4.ADDRESS": completed("")})
        assert Nmcli(runner=rec).lan_ip() is None
