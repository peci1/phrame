"""The web UI's Wi-Fi layer: the read/status/scan operations, the privileged
connect through the root helper, and the helper script itself.

The nmcli seams are faked, so everything here runs on the host; the helper is
also exercised end to end against a fake ``nmcli`` on PATH.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from webui.phrame_webui.wifi import WIFI_HELPER, Wifi, WifiError

REPO = Path(__file__).resolve().parents[2]
HELPER = REPO / "deploy" / "device" / "phrame-wifi"


def completed(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class FakeRunner:
    """Returns a canned result whose argv contains the matching substring."""

    def __init__(self, responses: list[tuple[str, object]]) -> None:
        self.responses = responses
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        self.calls.append(argv)
        joined = " ".join(argv)
        for substring, result in self.responses:
            if substring in joined:
                return result
        return completed("")


class FakeHelperRunner:
    """Records the helper invocations: the argv and what was fed to its stdin."""

    def __init__(self, result=None) -> None:
        self.result = result if result is not None else completed("")
        self.calls: list[tuple[list[str], str]] = []

    def __call__(self, argv, password):
        self.calls.append((argv, password))
        return self.result


DEVICE_CONNECTED = "wlan0:wifi:connected:Peciho sit\nlo:loopback:unavailable:\n"
DEVICE_DISCONNECTED = "wlan0:wifi:disconnected:\n"


class TestStatus:
    def test_connected(self):
        runner = FakeRunner(
            [
                ("IP4.ADDRESS", completed("192.168.1.42/24\n")),
                ("DEVICE,TYPE,STATE", completed(DEVICE_CONNECTED)),
            ]
        )
        assert Wifi(runner=runner).status() == {
            "connected": True,
            "ssid": "Peciho sit",
            "ip": "192.168.1.42",
        }

    def test_disconnected(self):
        runner = FakeRunner(
            [
                ("IP4.ADDRESS", completed("", returncode=1)),
                ("DEVICE,TYPE,STATE", completed(DEVICE_DISCONNECTED)),
            ]
        )
        status = Wifi(runner=runner).status()
        assert status["connected"] is False
        assert status["ssid"] is None
        assert status["ip"] is None


class TestScan:
    # two bands for NetA, an open network, and an SSID with an escaped colon
    SCAN = "NetA:80:WPA2\nNetB:45:\nNetA:60:WPA2\nMy\\:Net:30:WPA2\n"

    def test_dedups_keeps_strongest_and_sorts(self):
        networks = Wifi(runner=FakeRunner([("SSID,SIGNAL", completed(self.SCAN))])).scan()
        assert networks == [
            {"ssid": "NetA", "signal": 80, "security": "WPA2"},
            {"ssid": "NetB", "signal": 45, "security": ""},
            {"ssid": "My:Net", "signal": 30, "security": "WPA2"},
        ]

    def test_error_yields_no_networks(self):
        runner = FakeRunner([("SSID,SIGNAL", completed("", returncode=1))])
        assert Wifi(runner=runner).scan() == []

    def test_a_plain_scan_reads_the_cache_only(self):
        runner = FakeRunner([("SSID,SIGNAL", completed(self.SCAN))])
        Wifi(runner=runner).scan()
        assert [argv[-3:] for argv in runner.calls] == [["device", "wifi", "list"]]

    def test_a_rescan_asks_the_radio_and_samples_several_times(self, monkeypatch):
        """The rescan button used to redraw nmcli's cached list, so it looked
        broken; one scan pass also does not hear every network, so the result is
        the union of several samples."""
        monkeypatch.setattr("webui.phrame_webui.wifi.RESCAN_INTERVAL", 0.0)
        first = "NetA:80:WPA2\n"
        later = "NetA:80:WPA2\nNetC:70:WPA2\n"
        runner = SequenceRunner([first, first, later])
        helper = FakeHelperRunner()
        # strongest first, but NetC is there at all -- it only answered the
        # second and third samples
        assert Wifi(runner=runner, helper_runner=helper).scan(rescan=True) == [
            {"ssid": "NetA", "signal": 80, "security": "WPA2"},
            {"ssid": "NetC", "signal": 70, "security": "WPA2"},
        ]
        # the rescan itself goes through the root helper: nmcli refuses it from
        # an unprivileged caller ("not authorized"), so asking directly only ever
        # redrew the cached list -- the rescan button's whole symptom
        assert helper.calls == [(["sudo", "-n", WIFI_HELPER, "rescan"], "")]
        assert not any("rescan" in argv for argv in runner.calls)
        assert [argv[-3:] for argv in runner.calls] == [
            ["device", "wifi", "list"],
            ["device", "wifi", "list"],
            ["device", "wifi", "list"],
        ]

    def test_a_plain_scan_does_not_ask_the_radio(self):
        helper = FakeHelperRunner()
        runner = FakeRunner([("SSID,SIGNAL", completed(self.SCAN))])
        Wifi(runner=runner, helper_runner=helper).scan()
        assert helper.calls == []
        assert [argv[-3:] for argv in runner.calls] == [["device", "wifi", "list"]]

    def test_a_rescan_keeps_the_strongest_entry_across_samples(self, monkeypatch):
        monkeypatch.setattr("webui.phrame_webui.wifi.RESCAN_INTERVAL", 0.0)
        runner = SequenceRunner(["NetA:80:WPA2\n", "NetA:60:WPA2\n"])
        assert Wifi(runner=runner, helper_runner=FakeHelperRunner()).scan(rescan=True) == [
            {"ssid": "NetA", "signal": 80, "security": "WPA2"}
        ]


class TestConfigured:
    """The tab shows every saved connection, not only the one in use."""

    CONNECTIONS = (
        "Peciho sit:802-11-wireless:wlan0\nTRADR-CTU:802-11-wireless:\nWork VPN:802-11-ethernet:\n"
    )

    def test_lists_every_wifi_connection_with_the_active_one_first(self):
        runner = FakeRunner(
            [
                ("NAME,TYPE,DEVICE", completed(self.CONNECTIONS)),
                ("DEVICE,TYPE,STATE,CONNECTION", completed("wlan0:wifi:connected:Peciho sit\n")),
            ]
        )
        # the wired profile is not a Wi-Fi network and is left out
        assert Wifi(runner=runner).configured() == [
            {"name": "Peciho sit", "active": True},
            {"name": "TRADR-CTU", "active": False},
        ]

    def test_unreadable_state_is_an_empty_list(self):
        runner = FakeRunner([("NAME,TYPE,DEVICE", completed("", returncode=1))])
        assert Wifi(runner=runner).configured() == []


class SequenceRunner:
    """Returns a different canned scan for each ``wifi list`` call."""

    def __init__(self, outputs: list[str]) -> None:
        self._outputs = outputs
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        self.calls.append(argv)
        index = sum(1 for call in self.calls if "list" in call) - 1
        output = self._outputs[min(max(index, 0), len(self._outputs) - 1)]
        return completed(output)


class TestConnect:
    def test_uses_the_helper_with_the_password_on_stdin(self):
        connect = FakeHelperRunner()
        Wifi(helper_runner=connect).connect("Peciho sit", "secret")
        argv, password = connect.calls[0]
        assert argv == ["sudo", "-n", WIFI_HELPER, "connect", "Peciho sit", ""]
        assert password == "secret"

    def test_the_scanned_security_reaches_the_helper(self):
        """The helper picks the key management from it -- a WPA2/WPA3-transition
        AP takes wpa-psk, a WPA3-only one sae -- so it must be passed on."""
        connect = FakeHelperRunner()
        Wifi(helper_runner=connect).connect("TRADR-CTU", "secret", "WPA2")
        assert connect.calls[0][0] == ["sudo", "-n", WIFI_HELPER, "connect", "TRADR-CTU", "WPA2"]

    def test_open_network_sends_an_empty_password(self):
        connect = FakeHelperRunner()
        Wifi(helper_runner=connect).connect("OpenNet", "")
        assert connect.calls[0][1] == ""

    def test_failure_raises_with_the_helper_message(self):
        connect = FakeHelperRunner(completed("", returncode=1, stderr="Secrets were not specified"))
        with pytest.raises(WifiError, match="Secrets were not specified"):
            Wifi(helper_runner=connect).connect("Net", "wrong")

    def test_empty_ssid_never_invokes_the_helper(self):
        connect = FakeHelperRunner()
        with pytest.raises(WifiError):
            Wifi(helper_runner=connect).connect("", "pw")
        assert connect.calls == []


# -- the root helper script ------------------------------------------------


def load_helper():
    loader = importlib.machinery.SourceFileLoader("phrame_wifi_helper", str(HELPER))
    spec = importlib.util.spec_from_loader("phrame_wifi_helper", loader)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class TestKeyManagement:
    """The helper decides the profile's key management from the scanned network's
    nmcli SECURITY field."""

    def test_wpa2_takes_a_psk(self):
        assert load_helper().key_management("WPA2") == "wpa-psk"

    def test_a_transition_ap_takes_a_psk(self):
        """A WPA2/WPA3 transition AP also accepts a PSK client -- which is what
        lets an older client join it at all."""
        assert load_helper().key_management("WPA2 WPA3") == "wpa-psk"

    def test_wpa3_only_needs_sae(self):
        assert load_helper().key_management("WPA3") == "sae"
        assert load_helper().key_management("SAE") == "sae"

    def test_an_open_network_has_no_key_management(self):
        assert load_helper().key_management("") is None
        assert load_helper().key_management("--") is None

    def test_an_unknown_string_is_treated_as_a_psk_network(self):
        assert load_helper().key_management("something new") == "wpa-psk"


class TestHelperProfiles:
    """The helper writes an explicit profile instead of leaning on nmcli's
    implicit one, so a stale or half-filled profile cannot fail validation."""

    def test_a_new_secured_profile_is_complete(self):
        helper = load_helper()
        assert helper.add_argv("Net", "wpa-psk", "pw") == [
            "nmcli",
            "connection",
            "add",
            "type",
            "wifi",
            "con-name",
            "Net",
            "ifname",
            "wlan0",
            "ssid",
            "Net",
            "wifi-sec.key-mgmt",
            "wpa-psk",
            "wifi-sec.psk",
            "pw",
        ]

    def test_a_new_open_profile_carries_no_security(self):
        assert load_helper().add_argv("OpenNet", None, "") == [
            "nmcli",
            "connection",
            "add",
            "type",
            "wifi",
            "con-name",
            "OpenNet",
            "ifname",
            "wlan0",
            "ssid",
            "OpenNet",
        ]

    def test_repairing_an_existing_profile_sets_every_property(self):
        """The regression behind ``802-11-wireless-security.key-mgmt: property is
        missing``: nmcli's own connect reuses whatever profile matches the SSID
        and fails when it is partial, so the helper sets every property itself."""
        assert load_helper().modify_argv("TRADR-CTU", "wpa-psk", "pw") == [
            "nmcli",
            "connection",
            "modify",
            "TRADR-CTU",
            "802-11-wireless.ssid",
            "TRADR-CTU",
            "802-11-wireless-security.key-mgmt",
            "wpa-psk",
            "802-11-wireless-security.psk",
            "pw",
        ]

    def test_repairing_to_an_open_network_clears_stale_security(self):
        assert load_helper().modify_argv("OpenNet", None, "")[4:] == [
            "802-11-wireless.ssid",
            "OpenNet",
            "802-11-wireless-security.key-mgmt",
            "",
        ]


def fake_nmcli(tmp_path: Path, connections: str = "") -> tuple[Path, Path]:
    """A fake ``nmcli`` on PATH: it records every call and reports the given
    saved connections."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    recorder = tmp_path / "argv.txt"
    fake_nmcli = fake_bin / "nmcli"
    fake_nmcli.write_text(
        "#!/bin/bash\n"
        f'printf "%s\\n" "$@" >> {recorder}\n'
        # 'connection show' answers with the saved connection names
        'if [[ "$*" == *"connection show"* ]]; then\n'
        f"  printf '%b' '{connections.replace(chr(10), chr(92) + 'n')}';\n"
        "  exit 0;\n"
        "fi\n"
        'echo "Connection successfully activated"\n'
    )
    fake_nmcli.chmod(0o755)
    return fake_bin, recorder


class TestHelperEndToEnd:
    """Run the helper against a fake ``nmcli`` and check what it actually asks
    nmcli to do -- the passphrase arrives on the helper's stdin, never on the
    web UI's command line."""

    def test_connect_creates_the_profile_and_brings_it_up(self, tmp_path):
        fake_bin, recorder = fake_nmcli(tmp_path, connections="Other\\n")
        env = {**os.environ, "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"}
        result = subprocess.run(
            [sys.executable, str(HELPER), "connect", "TRADR-CTU", "WPA2"],
            input="secret-pass\n",
            capture_output=True,
            text=True,
            env=env,
        )
        assert result.returncode == 0, result.stderr
        assert recorder.read_text().splitlines() == [
            "-t",
            "-f",
            "NAME",
            "connection",
            "show",
            "connection",
            "add",
            "type",
            "wifi",
            "con-name",
            "TRADR-CTU",
            "ifname",
            "wlan0",
            "ssid",
            "TRADR-CTU",
            "wifi-sec.key-mgmt",
            "wpa-psk",
            "wifi-sec.psk",
            "secret-pass",
            "connection",
            "up",
            "TRADR-CTU",
            "ifname",
            "wlan0",
        ]

    def test_connect_repairs_an_existing_profile(self, tmp_path):
        fake_bin, recorder = fake_nmcli(tmp_path, connections="TRADR-CTU\\n")
        env = {**os.environ, "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"}
        result = subprocess.run(
            [sys.executable, str(HELPER), "connect", "TRADR-CTU", "WPA2"],
            input="secret-pass",
            capture_output=True,
            text=True,
            env=env,
        )
        assert result.returncode == 0, result.stderr
        # the fake nmcli records one argument per line
        args = recorder.read_text().splitlines()
        # the profile exists, so it is repaired rather than recreated
        assert "add" not in args
        start = args.index("modify") - 1  # the 'connection' verb before it
        assert args[start : start + 9] == [
            "connection",
            "modify",
            "TRADR-CTU",
            "802-11-wireless.ssid",
            "TRADR-CTU",
            "802-11-wireless-security.key-mgmt",
            "wpa-psk",
            "802-11-wireless-security.psk",
            "secret-pass",
        ]

    def test_rescan_asks_the_radio(self, tmp_path):
        fake_bin, recorder = fake_nmcli(tmp_path)
        env = {**os.environ, "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"}
        result = subprocess.run(
            [sys.executable, str(HELPER), "rescan"],
            input="",
            capture_output=True,
            text=True,
            env=env,
        )
        assert result.returncode == 0
        assert recorder.read_text().split() == ["device", "wifi", "rescan"]

    def test_unknown_action_exits_with_a_usage_error(self):
        result = subprocess.run(
            [sys.executable, str(HELPER), "bogus"], input="", capture_output=True, text=True
        )
        assert result.returncode == 2
        assert "usage" in result.stderr.lower()

    def test_connect_without_a_ssid_exits_with_a_usage_error(self):
        result = subprocess.run(
            [sys.executable, str(HELPER), "connect"], input="", capture_output=True, text=True
        )
        assert result.returncode == 2
        assert "usage" in result.stderr.lower()
