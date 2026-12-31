"""Provisioning state machine (``provision/phrame_provision/state.py``)."""

from __future__ import annotations

from provision.phrame_provision.state import Provisioner, State


class FakeOperations:
    """A scripted :class:`~provision.phrame_provision.operations.Operations`."""

    def __init__(
        self,
        *,
        network_configured: bool = False,
        credentials: list[tuple[str, str]] | None = None,
        connect_results: list[bool] | None = None,
        lan_ip: str | None = "192.168.1.50",
        portal_url: str = "http://192.168.4.1/",
    ) -> None:
        self._network_configured = network_configured
        self._credentials = list(credentials or [])
        self._connect_results = list(connect_results if connect_results is not None else [True])
        self._lan_ip = lan_ip
        self._portal_url = portal_url
        self.calls: list[str] = []
        self.qrs: list[str] = []
        self.errors: list[str] = []

    def network_configured(self) -> bool:
        self.calls.append("network_configured")
        return self._network_configured

    def portal_url(self) -> str:
        return self._portal_url

    def raise_ap(self) -> None:
        self.calls.append("raise_ap")

    def teardown_ap(self) -> None:
        self.calls.append("teardown_ap")

    def show_qr(self, text: str) -> None:
        self.calls.append("show_qr")
        self.qrs.append(text)

    def clear_panel(self) -> None:
        self.calls.append("clear_panel")

    def show_error(self, message: str) -> None:
        self.calls.append("show_error")
        self.errors.append(message)

    def wait_for_credentials(self) -> tuple[str, str] | None:
        self.calls.append("wait_for_credentials")
        return self._credentials.pop(0) if self._credentials else None

    def connect_wifi(self, ssid: str, password: str) -> bool:
        self.calls.append("connect_wifi")
        return self._connect_results.pop(0) if self._connect_results else True

    def start_engine(self) -> None:
        self.calls.append("start_engine")

    def lan_ip(self) -> str | None:
        self.calls.append("lan_ip")
        return self._lan_ip


def test_network_configured_hands_over_without_an_ap() -> None:
    ops = FakeOperations(network_configured=True)
    assert Provisioner(ops).run() is State.DONE
    assert "raise_ap" not in ops.calls
    assert ops.calls.count("start_engine") == 1
    assert ops.qrs == ["http://192.168.1.50/"]  # the web-UI QR


def test_no_network_provisions_through_the_portal() -> None:
    ops = FakeOperations(
        network_configured=False, credentials=[("home", "pw")], connect_results=[True]
    )
    assert Provisioner(ops).run() is State.DONE
    assert ops.calls == [
        "network_configured",
        "raise_ap",
        "show_qr",
        "wait_for_credentials",
        "connect_wifi",
        "teardown_ap",
        "start_engine",
        "lan_ip",
        "show_qr",
    ]
    # the portal QR first, then the web-UI QR
    assert ops.qrs == ["http://192.168.4.1/", "http://192.168.1.50/"]


def test_failed_connection_retries_through_the_portal() -> None:
    ops = FakeOperations(
        network_configured=False,
        credentials=[("home", "pw"), ("home", "pw2")],
        connect_results=[False, True],
    )
    assert Provisioner(ops).run() is State.DONE
    assert ops.errors and "home" in ops.errors[0]
    assert ops.calls.count("raise_ap") == 1  # the AP is raised once...
    assert ops.calls.count("teardown_ap") == 1  # ...and torn down once, on success
    assert ops.calls.count("connect_wifi") == 2


def test_max_attempts_gives_up() -> None:
    ops = FakeOperations(
        network_configured=False,
        credentials=[("home", "pw")] * 5,
        connect_results=[False] * 5,
    )
    assert Provisioner(ops, max_attempts=2).run() is State.FAILED
    assert ops.calls.count("connect_wifi") == 2
    assert "teardown_ap" not in ops.calls


def test_owner_giving_up_fails() -> None:
    ops = FakeOperations(network_configured=False, credentials=[])  # portal yields nothing
    assert Provisioner(ops).run() is State.FAILED
    assert "connect_wifi" not in ops.calls


def test_no_lan_ip_clears_the_panel() -> None:
    ops = FakeOperations(network_configured=True, lan_ip=None)
    assert Provisioner(ops).run() is State.DONE
    assert "clear_panel" in ops.calls
    assert ops.qrs == []


def test_step_advances_one_state_at_a_time() -> None:
    ops = FakeOperations(
        network_configured=False, credentials=[("home", "pw")], connect_results=[True]
    )
    provisioner = Provisioner(ops)
    assert provisioner.state is State.CHECK_NETWORK
    assert provisioner.step() is State.RAISE_AP
    assert provisioner.step() is State.SERVE_PORTAL
    assert provisioner.step() is State.CONNECTING
    assert provisioner.step() is State.START_ENGINE
    assert provisioner.step() is State.DONE
    assert provisioner.finished
    assert provisioner.step() is State.DONE  # terminal states are stable
