"""Power switch decision logic and daemon loop (``power/phrame_power``)."""

from __future__ import annotations

from pathlib import Path

import pytest

from power.phrame_power.daemon import run
from power.phrame_power.switch import PowerSwitch, PowerSwitchConfig

# a block file that never exists, so the override never interferes
NO_BLOCK = "/nonexistent/phrame-nopoweroff"


def make_switch(**overrides: object) -> tuple[PowerSwitch, list[int]]:
    fired: list[int] = []
    config = PowerSwitchConfig(block_file=NO_BLOCK, **overrides)  # type: ignore[arg-type]
    switch = PowerSwitch(config, shutdown=lambda: fired.append(1))
    return switch, fired


class TestPowerSwitch:
    def test_inactive_never_fires(self) -> None:
        switch, fired = make_switch()
        for tick in range(100):
            assert not switch.feed(1, tick * 0.05)  # active_low: 1 is inactive
        assert fired == []
        assert not switch.fired

    def test_hold_below_threshold_does_not_fire(self) -> None:
        switch, fired = make_switch(hold_ms=1500)
        for tick in range(20):  # 20 * 50ms = 1000ms < 1500ms
            assert not switch.feed(0, tick * 0.05)
        assert fired == []

    def test_hold_reaching_threshold_fires_once(self) -> None:
        switch, fired = make_switch(hold_ms=1500)
        # first active sample starts the window at t=0
        assert not switch.feed(0, 0.0)
        assert not switch.feed(0, 1.0)  # 1000ms < 1500ms
        assert switch.feed(0, 1.5)  # 1500ms reached -> fires
        assert fired == [1]
        assert switch.fired
        # once fired, further samples are inert
        assert not switch.feed(0, 2.0)
        assert fired == [1]

    def test_glitch_resets_the_hold_window(self) -> None:
        switch, fired = make_switch(hold_ms=1500)
        assert not switch.feed(0, 0.0)  # active, window starts
        assert not switch.feed(0, 1.0)  # 1000ms
        assert not switch.feed(1, 1.1)  # released -> window resets
        assert not switch.feed(0, 1.2)  # active again, window restarts at 1.2
        assert not switch.feed(0, 2.0)  # only 800ms since restart
        assert fired == []
        assert switch.feed(0, 2.7)  # 1500ms since 1.2 -> fires
        assert fired == [1]

    def test_maintenance_override_blocks_then_allows(self) -> None:
        blocked = {"value": True}
        fired: list[int] = []
        config = PowerSwitchConfig(hold_ms=1500, block_file=NO_BLOCK)
        switch = PowerSwitch(
            config,
            shutdown=lambda: fired.append(1),
            block_file_exists=lambda: blocked["value"],
        )
        switch.feed(0, 0.0)
        assert not switch.feed(0, 1.5)  # held, but override is up
        assert fired == []
        blocked["value"] = False
        assert switch.feed(0, 1.6)  # override gone -> fires
        assert fired == [1]

    def test_active_high_polarity(self) -> None:
        switch, fired = make_switch(active_low=False, hold_ms=1000)
        assert not switch.feed(0, 0.0)  # active_high: 0 is inactive
        assert not switch.feed(1, 0.0)  # active, window starts
        assert switch.feed(1, 1.0)  # 1000ms -> fires
        assert fired == [1]

    def test_block_file_defaults_to_home(self) -> None:
        config = PowerSwitchConfig()
        assert config.resolved_block_file == Path("~/.nopoweroff").expanduser()

    def test_non_positive_debounce_rejected(self) -> None:
        with pytest.raises(ValueError):
            PowerSwitchConfig(debounce_ms=0)

    def test_non_positive_hold_rejected(self) -> None:
        with pytest.raises(ValueError):
            PowerSwitchConfig(hold_ms=0)


class FakeClock:
    def __init__(self, step: float) -> None:
        self.t = 0.0
        self.step = step
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


class TestDaemonLoop:
    def test_powers_off_after_the_hold_and_stops(self, tmp_path: Path) -> None:
        clock = FakeClock(0.05)
        reads = {"n": 0}

        def read_pin() -> int:
            reads["n"] += 1
            return 1 if reads["n"] <= 10 else 0  # idle, then held active

        poweroffs: list[int] = []
        config = PowerSwitchConfig(debounce_ms=50, hold_ms=1500, block_file=str(tmp_path / "x"))
        run(
            config,
            read_pin=read_pin,
            now=clock.now,
            sleep=clock.sleep,
            poweroff=lambda: poweroffs.append(1),
        )
        assert poweroffs == [1]  # called exactly once
        assert clock.sleeps and clock.sleeps[0] == 0.05  # polls at debounce_ms
        assert reads["n"] > 10  # it really polled through the idle phase


class TestPoweroffCall:
    """The shutdown call (``power/phrame_power/poweroff.py``).

    The bench proved the hard-coded ``/usr/bin/systemctl`` wrong on old
    Raspbian (no usrmerge: the binary lives in ``/bin``), so the path is
    resolved at runtime and the tests pin that behaviour.
    """

    def test_systemctl_path_resolved_from_path(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from power.phrame_power import poweroff

        monkeypatch.setattr(poweroff.shutil, "which", lambda name: "/bin/systemctl")
        assert poweroff.systemctl_path() == "/bin/systemctl"

    def test_systemctl_path_missing_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from power.phrame_power import poweroff

        monkeypatch.setattr(poweroff.shutil, "which", lambda name: None)
        with pytest.raises(FileNotFoundError):
            poweroff.systemctl_path()

    def test_run_poweroff_uses_sudo_and_the_resolved_path(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from power.phrame_power import poweroff

        calls: list[list[str]] = []
        monkeypatch.setattr(poweroff.shutil, "which", lambda name: "/usr/bin/systemctl")
        monkeypatch.setattr(
            poweroff.subprocess, "run", lambda argv, check: calls.append(list(argv))
        )
        poweroff.run_poweroff()
        assert calls == [["sudo", "-n", "/usr/bin/systemctl", "poweroff"]]
