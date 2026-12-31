"""The touch-screen backend against a fake evdev.

``find_touch_device`` and ``TouchBackend`` import evdev lazily (it is Pi-only),
so no real ``/dev/input`` is needed here. The fake ``InputDevice`` deliberately
does NOT implement ``__enter__``/``__exit__``: the real ``evdev.InputDevice`` is
not a context manager, and the backend used to write ``with InputDevice(...)``
anyway -- which crashed the daemon with a TypeError the first time it ran on
real hardware. These tests pin that the backend opens and closes the device
explicitly, and that a touch down becomes a tap Event at the tap's x.

They also pin the 2026-12-30 recovery: a screen that vanishes from the USB bus
and re-enumerates as a *new* device leaves the daemon's file descriptor behind
with no wakeup, so the tap loop wakes on its own and re-detects -- and the
whole device lifecycle is logged, because the daemon's silence about it once
turned a thirty-second journalctl grep into a multi-hour forensic session.
"""

from __future__ import annotations

import glob
import logging
import select as select_module
import sys
import types
from collections.abc import Generator
from typing import cast

import pytest

from input.phrame_input import backend
from input.phrame_input.routing import Event

# evdev event codes (the values the real ecodes module uses)
EV_KEY = 0x01
EV_ABS = 0x03
ABS_X = 0x00
ABS_MT_POSITION_X = 0x35
BTN_TOUCH = 0x14A


class _FakeEvent:
    def __init__(self, type: int, code: int, value: int) -> None:
        self.type = type
        self.code = code
        self.value = value


class _FakeInputDevice:
    """Stands in for ``evdev.InputDevice`` -- notably NOT a context manager."""

    name = "Fake Screen"
    fd = 99  # a dummy; the tests patch ``select.select`` around it

    opened: list[_FakeInputDevice] = []
    _paths: set[str] = set()
    _capabilities: dict[int, list[int]] = {}
    _events: list[_FakeEvent] = []
    _fail_first_read = False

    def __init__(self, path: str) -> None:
        if path not in _FakeInputDevice._paths:
            raise OSError(f"no such device: {path}")
        self.path = path
        self.closed = False
        _FakeInputDevice.opened.append(self)

    def capabilities(self) -> dict[int, list[int]]:
        return _FakeInputDevice._capabilities

    def read(self) -> list[_FakeEvent]:
        if type(self)._fail_first_read:
            type(self)._fail_first_read = False
            raise OSError(19, "No such device")
        return list(_FakeInputDevice._events)

    def close(self) -> None:
        self.closed = True


def _make_module(name: str, **attributes: object) -> types.ModuleType:
    """A module object carrying ``attributes``. setattr is used so mypy does
    not require the attributes to be declared on the ModuleType."""
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


@pytest.fixture
def fake_evdev(monkeypatch: pytest.MonkeyPatch) -> type[_FakeInputDevice]:
    _FakeInputDevice.opened = []
    _FakeInputDevice._paths = set()
    _FakeInputDevice._capabilities = {}
    _FakeInputDevice._events = []
    _FakeInputDevice._fail_first_read = False
    ecodes = _make_module(
        "evdev.ecodes",
        EV_KEY=EV_KEY,
        EV_ABS=EV_ABS,
        ABS_X=ABS_X,
        ABS_MT_POSITION_X=ABS_MT_POSITION_X,
        BTN_TOUCH=BTN_TOUCH,
    )
    evdev = _make_module("evdev", InputDevice=_FakeInputDevice, ecodes=ecodes)
    monkeypatch.setitem(sys.modules, "evdev", evdev)
    monkeypatch.setitem(sys.modules, "evdev.ecodes", ecodes)
    return _FakeInputDevice


@pytest.fixture
def readable_select(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make ``select.select`` report the fake device readable at once."""
    monkeypatch.setattr(select_module, "select", lambda fds, _w, _x, _t: (list(fds), [], []))


class TestFindTouchDevice:
    def test_returns_the_first_device_with_absolute_axes(
        self, fake_evdev: type[_FakeInputDevice], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_evdev._paths = {"/dev/input/event0", "/dev/input/event1"}
        fake_evdev._capabilities = {EV_ABS: [ABS_X]}
        monkeypatch.setattr(
            glob, "glob", lambda pattern: ["/dev/input/event0", "/dev/input/event1"]
        )
        assert backend.find_touch_device("/dev/input/event*") == "/dev/input/event0"
        assert all(device.closed for device in fake_evdev.opened)  # probe released

    def test_skips_a_device_without_absolute_axes(
        self, fake_evdev: type[_FakeInputDevice], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_evdev._paths = {"/dev/input/event0"}
        fake_evdev._capabilities = {}  # no EV_ABS: a button board, not a screen
        monkeypatch.setattr(glob, "glob", lambda pattern: ["/dev/input/event0"])
        assert backend.find_touch_device("/dev/input/event*") is None

    def test_no_screen_returns_none(
        self, fake_evdev: type[_FakeInputDevice], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(glob, "glob", lambda pattern: [])
        assert backend.find_touch_device("/dev/input/event*") is None


class TestTouchBackend:
    def test_a_touch_down_becomes_a_tap_event_and_the_device_is_released(
        self, fake_evdev: type[_FakeInputDevice], readable_select: None
    ) -> None:
        fake_evdev._paths = {"/dev/input/event0"}
        fake_evdev._events = [_FakeEvent(EV_KEY, BTN_TOUCH, 1)]
        touch = backend.TouchBackend(device="/dev/input/event0")
        stream = cast("Generator[Event, None, None]", touch.events())
        event = next(stream)
        stream.close()  # the daemon stopping must release the device
        assert event.button is None
        assert event.x == 0.0  # ABS_X was never set
        assert all(device.closed for device in fake_evdev.opened)

    def test_the_tap_carries_the_last_absolute_x(
        self, fake_evdev: type[_FakeInputDevice], readable_select: None
    ) -> None:
        fake_evdev._paths = {"/dev/input/event0"}
        fake_evdev._events = [
            _FakeEvent(EV_ABS, ABS_MT_POSITION_X, 400),  # move to x=400
            _FakeEvent(EV_KEY, BTN_TOUCH, 1),  # touch down -> tap at x=400
        ]
        touch = backend.TouchBackend(device="/dev/input/event0")
        stream = cast("Generator[Event, None, None]", touch.events())
        event = next(stream)
        stream.close()
        assert event.x == 400.0


class TestTouchBackendLifecycle:
    """The device lifecycle must be visible in the journal, and the backend
    must recover from a screen that vanishes and comes back as a new device."""

    def test_the_open_device_is_logged(
        self,
        fake_evdev: type[_FakeInputDevice],
        readable_select: None,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        fake_evdev._paths = {"/dev/input/event0"}
        fake_evdev._events = [_FakeEvent(EV_KEY, BTN_TOUCH, 1)]
        touch = backend.TouchBackend(device="/dev/input/event0")
        stream = cast("Generator[Event, None, None]", touch.events())
        with caplog.at_level(logging.INFO, logger="input.phrame_input.backend"):
            next(stream)
            stream.close()
        assert any(
            "touch: reading /dev/input/event0 (Fake Screen)" in record.getMessage()
            for record in caplog.records
        )

    def test_a_device_that_dies_mid_read_is_logged_and_reopened(
        self,
        fake_evdev: type[_FakeInputDevice],
        readable_select: None,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        fake_evdev._paths = {"/dev/input/event0"}
        fake_evdev._events = [_FakeEvent(EV_KEY, BTN_TOUCH, 1)]
        fake_evdev._fail_first_read = True  # the screen goes away under the read
        touch = backend.TouchBackend(device="/dev/input/event0", retry_seconds=0.001)
        stream = cast("Generator[Event, None, None]", touch.events())
        with caplog.at_level(logging.WARNING, logger="input.phrame_input.backend"):
            event = next(stream)  # recovers and delivers the tap
            # the dead handle was released, the reopened one is running
            assert fake_evdev.opened[0].closed and not fake_evdev.opened[1].closed
            stream.close()
        assert event.button is None
        warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("went away" in message for message in warnings)
        assert len(fake_evdev.opened) == 2  # the dead handle released, a new one opened
        assert fake_evdev.opened[1].closed  # stopping the daemon releases it too

    def test_a_silently_dead_screen_is_detected_and_reopened(
        self,
        fake_evdev: type[_FakeInputDevice],
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The 2026-12-30 case: the screen re-enumerates as a new device while
        the daemon holds the old descriptor. ``select`` on the old fd never
        wakes, so the liveness check must catch it and reopen the new one."""
        fake_evdev._paths = {"/dev/input/event0"}
        fake_evdev._events = [_FakeEvent(EV_KEY, BTN_TOUCH, 1)]

        select_calls = {"n": 0}

        def fake_select(
            fds: list[int], _w: object, _x: object, _t: object
        ) -> tuple[list[int], list[int], list[int]]:
            select_calls["n"] += 1
            if select_calls["n"] == 1:
                return ([], [], [])  # the dead fd: select never wakes
            return (list(fds), [], [])  # the reopened fd delivers

        monkeypatch.setattr(select_module, "select", fake_select)
        # the old descriptor's identity vs the node's new one
        monkeypatch.setattr(backend, "_file_identity", lambda _fd: (13, 64, 0x101))
        monkeypatch.setattr(backend, "_file_identity_at", lambda _path: (13, 64, 0x202))

        touch = backend.TouchBackend(device="/dev/input/event0", retry_seconds=0.001)
        stream = cast("Generator[Event, None, None]", touch.events())
        with caplog.at_level(logging.WARNING, logger="input.phrame_input.backend"):
            event = next(stream)  # recovers and delivers the tap
            stream.close()
        assert event.button is None
        warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("re-enumerated" in message for message in warnings)
        assert len(fake_evdev.opened) == 2

    def test_a_staying_away_device_warns_at_most_once_per_minute(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        touch = backend.TouchBackend(device="/dev/input/event0", retry_seconds=0.001)
        with caplog.at_level(logging.WARNING, logger="input.phrame_input.backend"):
            touch._warn("touch: no touch screen on the bus")
            touch._warn("touch: no touch screen on the bus")  # within the interval
        warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert len(warnings) == 1


class TestRaiseIfReEnumerated:
    def test_matching_identities_pass(self, monkeypatch: pytest.MonkeyPatch) -> None:
        device = types.SimpleNamespace(fd=1, path="/dev/input/event0")
        monkeypatch.setattr(backend, "_file_identity", lambda _fd: (0, 8156))
        monkeypatch.setattr(backend, "_file_identity_at", lambda _path: (0, 8156))
        backend._raise_if_re_enumerated(device)  # must not raise

    def test_a_new_inode_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        device = types.SimpleNamespace(fd=1, path="/dev/input/event0")
        monkeypatch.setattr(backend, "_file_identity", lambda _fd: (0, 8156))
        monkeypatch.setattr(backend, "_file_identity_at", lambda _path: (0, 183))
        with pytest.raises(OSError, match="re-enumerated"):
            backend._raise_if_re_enumerated(device)

    def test_a_missing_node_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        device = types.SimpleNamespace(fd=1, path="/dev/input/event0")
        monkeypatch.setattr(backend, "_file_identity", lambda _fd: (0, 8156))

        def gone(_path: str) -> tuple[int, int]:
            raise FileNotFoundError(2, "No such file or directory")

        monkeypatch.setattr(backend, "_file_identity_at", gone)
        with pytest.raises(OSError, match="went away"):
            backend._raise_if_re_enumerated(device)


class TestTPhatLongPress:
    """The hold that tells a short press from the Wifi key's long press is only
    measured if the press handler gets registered -- and the vendored touchphat
    library exposes the press callback as ``on_touch``, not ``on_press``
    (2026-12-30: the daemon looked for ``on_press``, found nothing, every
    release read held_s = 0.0, and the long press did nothing)."""

    def test_the_press_handler_is_registered_through_on_touch(self) -> None:
        """The frame's library (touchphat 0.0.1) has ``on_touch`` and no
        ``on_press``; the press stamp must go through ``on_touch``."""
        registered: list[str] = []

        def on_touch(pad: str, handler: object = None) -> object:
            def decorate(h: object) -> None:
                registered.append("on_touch")

            return decorate

        backend.TPhatBackend()._register_press(types.SimpleNamespace(on_touch=on_touch), "C")
        assert registered == ["on_touch"]

    def test_on_press_still_wins_when_the_library_has_it(self) -> None:
        registered: list[str] = []

        def on_press(pad: str, handler: object = None) -> object:
            return lambda _h: registered.append("on_press")

        backend.TPhatBackend()._register_press(
            types.SimpleNamespace(on_press=on_press, on_touch=None), "C"
        )
        assert registered == ["on_press"]

    def test_a_library_with_neither_press_api_registers_nothing(self) -> None:
        b = backend.TPhatBackend()  # degrades to release-only, must not raise
        b._register_press(types.SimpleNamespace(), "C")
        assert b._press_t == {}

    def test_the_hold_is_measured_from_press_to_release(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Press stamps the time, release computes the hold; a hold of at least
        ``hold_ms`` is what turns the short action into the long one (the router
        side of the split is tested in test_input_routing.py)."""
        b = backend.TPhatBackend()
        clock = iter([10.0, 12.0])  # press at 10.0, release at 12.0
        monkeypatch.setattr(backend.time, "monotonic", lambda: next(clock))
        b._make_press_handler("C")(None)
        b._make_release_handler("C")(None)
        event = b._queue.get_nowait()
        assert event.button == "C"
        assert event.held_s == 2.0
