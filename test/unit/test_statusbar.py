"""The fim statusbar popup sender (``input/phrame_input/statusbar.py``).

A fake ``connect`` records the bytes each command sends, so the exact fim
protocol (and the lat2-console encoding of the text) is verified without a
frame. The auto-hide timer is exercised with short real timeouts.
"""

from __future__ import annotations

import time
from typing import Literal

from input.phrame_input.console_codec import encode
from input.phrame_input.statusbar import _HIDE, _SHOW, Statusbar


class FakeSocket:
    """Records ``sendall``; behaves like a socket context manager."""

    def __init__(self, sink: list[bytes]) -> None:
        self._sink = sink

    def __enter__(self) -> FakeSocket:
        return self

    def __exit__(self, *exc: object) -> Literal[False]:
        return False

    def sendall(self, data: bytes) -> None:
        self._sink.append(data)


class FakeConnect:
    """A ``connect()`` that records sockets and fails the first N calls."""

    def __init__(self, fail_first: int = 0) -> None:
        self.sink: list[bytes] = []
        self.calls = 0
        self.fail_first = fail_first

    def __call__(self, addr: tuple[str, int], timeout: float | None = None) -> FakeSocket:
        self.calls += 1
        if self.calls <= self.fail_first:
            raise ConnectionRefusedError("fim not up yet")
        return FakeSocket(self.sink)


def build(connect: FakeConnect) -> Statusbar:
    return Statusbar("h", 1, retries=5, retry_delay=0, connect=connect)


def test_show_sends_the_encoded_popup():
    connect = FakeConnect()
    build(connect).show("Přehrávání")
    assert connect.sink == [_SHOW % encode("Přehrávání")]


def test_hide_sends_the_hide_command():
    connect = FakeConnect()
    build(connect).hide()
    assert connect.sink == [_HIDE]


def test_hide_default_sends_the_hide_command():
    connect = FakeConnect()
    build(connect).hide_default()
    assert connect.sink == [_HIDE]


def test_send_retries_until_the_socket_is_free():
    # fim serves one connection at a time; a send must outlive the engine's reload
    connect = FakeConnect(fail_first=2)
    build(connect).show("Pauza")
    assert connect.calls == 3  # two refusals, then success
    assert connect.sink == [_SHOW % encode("Pauza")]


def test_send_gives_up_after_retries_without_raising():
    connect = FakeConnect(fail_first=99)
    build(connect).show("Pauza")  # logs a warning; must not raise
    assert connect.calls == 5
    assert connect.sink == []


def test_auto_hide_fires_after_the_timeout():
    connect = FakeConnect()
    build(connect).show("Pauza", timeout=0.1)
    assert connect.sink == [_SHOW % encode("Pauza")]
    time.sleep(0.4)
    assert connect.sink == [_SHOW % encode("Pauza"), _HIDE]


def test_a_new_show_cancels_the_previous_auto_hide():
    connect = FakeConnect()
    sb = build(connect)
    sb.show("first", timeout=0.2)
    sb.show("second", timeout=0.2)  # cancels the first show's timer
    time.sleep(0.5)
    assert connect.sink.count(_HIDE) == 1  # only the second show's timer fired
    assert connect.sink[-1] == _HIDE
