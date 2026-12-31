"""The service entry point: what happens around the state machine run."""

from __future__ import annotations

import subprocess

from provision.phrame_provision import __main__ as entry
from provision.phrame_provision.state import State


class Ops:
    """The smallest Operations stand-in for the entry-point tests."""

    def __init__(self, result: State):
        self._result = result
        self.teardowns = 0

    def network_configured(self) -> bool:
        # DONE takes the immediate handover path; FAILED walks the full
        # raise-AP -> portal -> timeout path.
        return self._result is State.DONE

    def portal_url(self) -> str:
        return "http://portal/"

    def raise_ap(self) -> None:
        pass

    def teardown_ap(self) -> None:
        self.teardowns += 1

    def show_qr(self, text: str) -> None:
        pass

    def clear_panel(self) -> None:
        pass

    def show_error(self, message: str) -> None:
        pass

    def wait_for_credentials(self):
        return None

    def connect_wifi(self, ssid: str, password: str) -> bool:
        return False

    def start_engine(self) -> None:
        pass

    def lan_ip(self) -> str | None:
        return None


def run_main(monkeypatch, result: State) -> tuple[int, Ops, list[list[str]]]:
    ops = Ops(result)
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(args=argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(entry.subprocess, "run", fake_run)
    monkeypatch.setattr(entry, "LinuxOperations", lambda **kwargs: ops)
    return entry.main([]), ops, calls


class TestMain:
    def test_done_disables_the_unit_and_exits_zero(self, monkeypatch) -> None:
        code, _ops, calls = run_main(monkeypatch, State.DONE)
        assert code == 0
        assert calls == [["systemctl", "disable", "phrame-provision.service"]]

    def test_failed_tears_the_ap_down_and_exits_one(self, monkeypatch) -> None:
        code, ops, _calls = run_main(monkeypatch, State.FAILED)
        assert code == 1
        assert ops.teardowns == 1  # no access point left behind

    def test_failed_survives_a_broken_teardown(self, monkeypatch) -> None:
        code, ops, _calls = run_main(monkeypatch, State.FAILED)

        def broken() -> None:
            raise RuntimeError("nmcli gone")

        ops.teardown_ap = broken  # type: ignore[method-assign]
        # Re-run with the broken teardown: the exit code must stay 1.
        monkeypatch.setattr(entry, "LinuxOperations", lambda **kwargs: ops)
        assert entry.main([]) == 1
