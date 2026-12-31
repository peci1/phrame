"""LinuxOperations: the wiring between the state machine and the real seams.

Every collaborator (nmcli, portal, panel, systemctl) is a recorder, so the
composition is checked without hardware: what gets raised, what gets re-raised
after a failed attempt, what the QR payloads look like, and the exact
systemctl handoff argv.
"""

from __future__ import annotations

import subprocess

from provision.phrame_provision.ops import LinuxOperations
from provision.phrame_provision.state import Provisioner, State


class FakeNm:
    def __init__(self, *, ready: bool = False, connect_ok: bool = True):
        self._ready = ready
        self._connect_ok = connect_ok
        self.calls: list[tuple] = []

    def network_ready(self) -> bool:
        self.calls.append(("network_ready",))
        return self._ready

    def wifi_configured(self) -> bool:
        self.calls.append(("wifi_configured",))
        return self._ready

    def raise_ap(self, ssid: str, password: str) -> None:
        self.calls.append(("raise_ap", ssid, password))

    def teardown_ap(self) -> None:
        self.calls.append(("teardown_ap",))

    def connect_wifi(self, ssid: str, password: str | None) -> bool:
        self.calls.append(("connect_wifi", ssid, password))
        return self._connect_ok

    def scan(self) -> list[str]:
        return ["Home"]

    def lan_ip(self) -> str | None:
        self.calls.append(("lan_ip",))
        return "192.168.1.50"


class FakePortal:
    def __init__(self):
        self.started = 0
        self.stopped = 0
        self.statuses: list[tuple[str, str]] = []
        self.credentials: list[tuple[str, str]] = []
        self.timeout: float | None = None

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1

    def set_status(self, state: str, message: str = "") -> None:
        self.statuses.append((state, message))

    def wait_for_credentials(self, timeout: float | None = None):
        self.timeout = timeout
        return self.credentials.pop(0) if self.credentials else None


class FakePanel:
    def __init__(self):
        self.shown: list[tuple[str, tuple[str, ...]]] = []
        self.cleared = 0

    def show(self, text: str, hints: tuple[str, ...] = ()) -> None:
        self.shown.append((text, hints))

    def clear(self) -> None:
        self.cleared += 1


def make_ops(**kwargs) -> tuple[LinuxOperations, FakeNm, FakePortal, FakePanel, list[list[str]]]:
    # The boot-time network wait defaults to zero here so the flow tests do
    # not sit through the production 45 s; the wait loop has its own test.
    defaults: dict = {"network_wait": 0.0, "network_poll": 0.0}
    nm = FakeNm(**{k: v for k, v in kwargs.items() if k in ("ready", "connect_ok")})
    portal = FakePortal()
    panel = FakePanel()
    systemctl: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        systemctl.append(argv)
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")

    ops = LinuxOperations(
        nm=nm,  # type: ignore[arg-type]
        portal=portal,  # type: ignore[arg-type]
        panel=panel,  # type: ignore[arg-type]
        ap_password="testpass",
        run_command=run,
        **{
            **defaults,
            **{k: v for k, v in kwargs.items() if k not in ("ready", "connect_ok")},
        },
    )
    return ops, nm, portal, panel, systemctl


class TestNetworkCheck:
    def test_ready_hands_over_without_touching_the_ap(self) -> None:
        ops, nm, portal, _panel, systemctl = make_ops(ready=True)
        assert Provisioner(ops).run() is State.DONE
        assert ("raise_ap",) not in [c[0] for c in nm.calls]
        assert portal.started == 0
        assert systemctl == [["systemctl", "start", "--no-block", "phrame-engine.service"]]

    def test_waits_for_network_manager_at_boot(self) -> None:
        # The clock advances only through the injected sleep; the nmcli probe
        # fails until the deadline passes.
        clock = iter([0.0, 10.0, 20.0, 30.0, 40.0, 50.0])
        slept: list[float] = []
        ops, nm, _portal, _panel, _systemctl = make_ops(
            ready=False,
            network_wait=45.0,
            network_poll=10.0,
            sleep=slept.append,
            monotonic=lambda: next(clock),
        )
        assert ops.network_configured() is False
        assert slept == [10.0, 10.0, 10.0, 10.0]  # t=0,10,20,30 probed; t=40 is past the deadline
        # Each poll asks both seams (saved profile, then association).
        assert nm.calls.count(("wifi_configured",)) == 5
        assert nm.calls.count(("network_ready",)) == 5

    def test_force_ap_skips_the_check(self) -> None:
        ops, nm, _portal, _panel, _systemctl = make_ops(ready=True, force_ap=True)
        assert not ops.network_configured()
        assert nm.calls == []  # not even queried


class TestProvisioningFlow:
    def test_full_flow_raises_ap_serves_portal_and_hands_over(self) -> None:
        ops, nm, portal, panel, systemctl = make_ops(ready=False)
        portal.credentials = [("home", "pw")]
        assert Provisioner(ops).run() is State.DONE
        assert nm.calls == [
            ("wifi_configured",),
            ("network_ready",),
            ("raise_ap", "phrame-setup", "testpass"),
            ("connect_wifi", "home", "pw"),
            ("teardown_ap",),
            ("lan_ip",),
        ]
        assert portal.started == 1 and portal.stopped == 1
        # The portal QR is a WiFi setup code with the portal hint; the final
        # QR is the phone web app's address including its port (not the engine's
        # 8080 WebUI -- the owner opens the app, 2026-12-31 finding).
        assert panel.shown[0][0] == "WIFI:S:phrame-setup;T:WPA;P:testpass;;"
        assert panel.shown[0][1] == ("portal: http://10.42.0.1",)
        assert panel.shown[1] == ("http://192.168.1.50:8081/", ())

    def test_failed_attempt_re_raises_the_ap_for_the_retry(self) -> None:
        ops, nm, portal, _panel, _systemctl = make_ops(ready=False)
        portal.credentials = [("home", "bad"), ("home", "pw")]
        # The first attempt fails; the second succeeds after re-raising the AP.
        attempts = {"n": 0}

        def flaky(ssid: str, password: str | None) -> bool:
            nm.calls.append(("connect_wifi", ssid, password))
            attempts["n"] += 1
            return attempts["n"] > 1

        nm.connect_wifi = flaky  # type: ignore[method-assign]
        assert Provisioner(ops).run() is State.DONE
        raise_ap_calls = [c for c in nm.calls if c[0] == "raise_ap"]
        assert len(raise_ap_calls) == 2  # initial + re-raise after the failure
        assert raise_ap_calls[1] == ("raise_ap", "phrame-setup", "testpass")
        # The failure reached the owner's phone (the polling status page).
        assert portal.statuses[0] == ("failed", "Could not connect to 'home'; try again.")

    def test_owner_giving_up_tears_the_ap_down(self) -> None:
        ops, nm, portal, panel, _systemctl = make_ops(ready=False)
        assert Provisioner(ops).run() is State.FAILED  # no credentials queued
        # __main__ does the cleanup on FAILED; the ops seam itself must work:
        ops.teardown_ap()
        assert portal.stopped == 1
        assert ("teardown_ap",) in nm.calls


class TestPayloads:
    def test_portal_url_is_a_wifi_setup_code(self) -> None:
        ops, _nm, _portal, _panel, _systemctl = make_ops(ready=True)
        assert ops.portal_url() == "WIFI:S:phrame-setup;T:WPA;P:testpass;;"

    def test_lan_ip_carries_the_phone_web_app_port(self) -> None:
        ops, _nm, _portal, _panel, _systemctl = make_ops(ready=True)
        assert ops.lan_ip() == "192.168.1.50:8081"

    def test_lan_ip_none_when_the_frame_has_no_address(self) -> None:
        ops, nm, _portal, _panel, _systemctl = make_ops(ready=True)
        nm.lan_ip = lambda: None  # type: ignore[method-assign]
        assert ops.lan_ip() is None

    def test_wait_for_credentials_passes_the_portal_timeout(self) -> None:
        ops, _nm, portal, _panel, _systemctl = make_ops(ready=True, portal_timeout=42.0)
        assert ops.wait_for_credentials() is None
        assert portal.timeout == 42.0

    def test_show_error_reaches_the_phones_polling_page(self) -> None:
        ops, _nm, portal, _panel, _systemctl = make_ops(ready=True)
        ops.show_error("Could not connect to 'home'; try again.")
        assert portal.statuses[-1][0] == "failed"
        assert "home" in portal.statuses[-1][1]
