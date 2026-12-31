"""The QR key: the connection probe and the panel popup (``connection.py``,
``panel_qr.py``).

Both are faked at their seams -- nmcli's output and fim's command socket -- so
the whole key is verified on the host. What only the frame can show is that fim
accepts the commands; the exact strings are pinned here so a change to them is
a deliberate one.
"""

from __future__ import annotations

import subprocess
from typing import Literal

import pytest

from input.phrame_input import connection
from input.phrame_input.panel_qr import PanelQr

DEVICES = "wlan0:wifi:connected:Peciho sit\nlo:loopback:unavailable:\n"
NO_DEVICES = "wlan0:wifi:disconnected:\nlo:loopback:unavailable:\n"


def completed(stdout: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout)


class FakeSocket:
    def __init__(self, sent: list[str]) -> None:
        self._sent = sent

    def __enter__(self) -> FakeSocket:
        return self

    def __exit__(self, *exc: object) -> Literal[False]:
        return False

    def sendall(self, data: bytes) -> None:
        self._sent.append(data.decode())


# -- the connection probe ---------------------------------------------------


def devices(argv):
    """An nmcli that reports a connected wlan0."""
    return completed(DEVICES)


def addresses(argv):
    """The same, with an address on the connected interface."""
    if "show" in argv:
        return completed("IP4.ADDRESS[1]: 192.168.1.42/24\n")
    return completed(DEVICES)


class TestConnection:
    def test_connected(self):
        assert connection.is_connected(devices) is True

    def test_disconnected(self):
        assert connection.is_connected(lambda argv: completed(NO_DEVICES)) is False

    def test_nmcli_failing_reads_as_offline(self):
        # a failing nmcli must not look connected: the QR key would then try to
        # show a QR of an address the frame does not have
        assert connection.is_connected(lambda argv: completed("", 1)) is False

    def test_the_address_drops_the_prefix_length(self):
        assert connection.local_address(addresses) == "192.168.1.42"

    def test_no_address_while_offline(self):
        assert connection.local_address(lambda argv: completed(NO_DEVICES)) is None

    def test_connected_ssid_reads_the_in_use_network(self):
        # `nmcli -t -f IN-USE,SSID device wifi` marks the connected network
        # with a leading '*'; that name is what the QR screen shows (owner's
        # request, 2026-12-31).
        def wifi(argv):
            assert argv == ["nmcli", "-t", "-f", "IN-USE,SSID", "device", "wifi"]
            return completed("*:Peciho sit\n:Other net\n")

        assert connection.connected_ssid(wifi) == "Peciho sit"

    def test_connected_ssid_unescapes_colons(self):
        # nmcli escapes ':' inside a terse value; the SSID is shown verbatim.
        def wifi(argv):
            return completed("*:My\\:Net\n")

        assert connection.connected_ssid(wifi) == "My:Net"

    def test_connected_ssid_none_when_offline(self):
        assert connection.connected_ssid(lambda argv: completed(NO_DEVICES)) is None
        assert connection.connected_ssid(lambda argv: completed("", 1)) is None


# -- the panel popup --------------------------------------------------------


@pytest.fixture
def sent() -> list[str]:
    return []


@pytest.fixture
def qr(sent, tmp_path):
    return PanelQr(
        "127.0.0.1",
        9999,
        url_provider=lambda: "http://192.168.1.42:8081",
        timeout=30.0,
        directory=tmp_path,
        connect=lambda address, timeout=None: FakeSocket(sent),
    )


class TestPanelQr:
    def test_showing_pushes_the_file_and_jumps_to_it(self, qr, sent, tmp_path):
        qr.toggle()
        assert sent == [f"list 'push' '{tmp_path / 'qr.jpg'}'; $;"]
        assert qr.shown is True
        assert (tmp_path / "qr.jpg").is_file()

    def test_a_second_press_takes_it_down_and_restores_the_photo(self, qr, sent):
        qr.toggle()
        qr.toggle()
        # remove the pushed file, then force fim to redraw what is left
        assert sent[-1] == "list 'remove'; reload 1;"
        assert qr.shown is False

    def test_hiding_when_nothing_is_shown_sends_nothing(self, qr, sent):
        qr.hide()
        assert sent == []

    def test_the_popup_is_removed_on_its_own(self, qr, sent):
        """A photo change while the QR is up reloads the QR, so the popup must
        not depend on anyone pressing the key again."""
        qr.toggle()
        sent.clear()
        qr._timer.cancel()  # stand in for the timeout firing
        qr.hide()
        assert sent == ["list 'remove'; reload 1;"]

    def test_nothing_is_shown_without_an_address(self, tmp_path, sent):
        panel = PanelQr(
            url_provider=lambda: None,
            directory=tmp_path,
            connect=lambda address, timeout=None: FakeSocket(sent),
        )
        panel.toggle()
        assert sent == []
        assert panel.shown is False

    def test_a_render_failure_does_not_raise(self, tmp_path, sent, monkeypatch):
        """A QR that cannot be drawn must never take the input daemon down."""

        def boom(url, path, network=None):
            raise RuntimeError("no font")

        monkeypatch.setattr("input.phrame_input.panel_qr.render_qr", boom)
        panel = PanelQr(
            url_provider=lambda: "http://x",
            directory=tmp_path,
            connect=lambda address, timeout=None: FakeSocket(sent),
        )
        panel.toggle()
        assert panel.shown is False
        assert sent == []

    def test_the_image_is_panel_sized_and_has_a_symbol(self, tmp_path):
        pytest.importorskip("segno")
        from PIL import Image

        from input.phrame_input.panel_qr import PANEL_SIZE, render_qr

        image = Image.open(render_qr("http://192.168.1.42:8081", tmp_path / "qr.jpg"))
        assert image.size == PANEL_SIZE
        # a black background with a white symbol somewhere on it
        assert image.getextrema() == ((0, 255), (0, 255), (0, 255))

    def test_the_network_name_is_drawn_under_the_address(self, tmp_path):
        pytest.importorskip("segno")
        from PIL import Image

        from input.phrame_input.panel_qr import PANEL_SIZE, render_qr

        plain = Image.open(render_qr("http://192.168.1.42:8081", tmp_path / "plain.jpg")).convert(
            "L"
        )
        named = Image.open(
            render_qr("http://192.168.1.42:8081", tmp_path / "named.jpg", network="Peciho sit")
        ).convert("L")
        # the symbol area (top 75%) is identical; the band under the address
        # gains the network name
        height = PANEL_SIZE[1]
        split = int(height * 0.75)
        assert (
            plain.crop((0, 0, PANEL_SIZE[0], split)).tobytes()
            == named.crop((0, 0, PANEL_SIZE[0], split)).tobytes()
        )
        band = (0, split, PANEL_SIZE[0], height)
        assert plain.crop(band).tobytes() != named.crop(band).tobytes()
        assert named.crop(band).getextrema()[1] > 128  # white text on the black panel


# -- the wiring: the daemon's pieces must know about each other --------------


class _QuietStatusbar:
    """Stands in for the real statusbar: no fim to talk to on the host."""

    def __init__(self, host: str, port: int) -> None:
        self.hidden = False

    def hide_default(self) -> None:
        self.hidden = True

    def close(self) -> None:
        pass


def _build(main_mod, tmp_path, sent, **slideshow):
    """``build_control_plane`` with the frame's seams faked (nmcli, fim, fs)."""
    return main_mod.build_control_plane(
        "http://127.0.0.1:8080",
        "127.0.0.1",
        9999,
        slideshow=slideshow,
        panel={"directory": tmp_path, "connect": lambda address, timeout=None: FakeSocket(sent)},
    )


def test_the_qr_key_reaches_the_frames_address(tmp_path, sent, monkeypatch):
    """Regression: the popup was once wired without a URL provider, so pressing
    the key logged "the frame has no address" even on a connected frame."""
    from input.phrame_input import __main__ as main_mod
    from input.phrame_input.actions import Action

    monkeypatch.setattr(main_mod, "Statusbar", _QuietStatusbar)
    monkeypatch.setattr(main_mod, "connected_ssid", lambda runner=None: None)
    executor, _statusbar, panel = _build(
        main_mod,
        tmp_path,
        sent,
        connected=lambda: True,
        address=lambda: "192.168.1.42",
    )
    executor.execute(Action.QR)
    assert sent == [f"list 'push' '{tmp_path / 'qr.jpg'}'; $;"]
    assert panel.shown is True


def test_the_popup_follows_a_changed_address(tmp_path, sent, monkeypatch):
    """The URL is asked of the frame on every press, not baked in at start:
    a frame that moved networks shows the address it has *now*."""
    from input.phrame_input import __main__ as main_mod
    from input.phrame_input.actions import Action

    monkeypatch.setattr(main_mod, "Statusbar", _QuietStatusbar)
    monkeypatch.setattr(main_mod, "connected_ssid", lambda runner=None: None)
    shown: list[str] = []

    def record(url, path, network=None):  # stand in for the render: keep the URL
        shown.append(url)
        return path

    monkeypatch.setattr("input.phrame_input.panel_qr.render_qr", record)
    address = {"value": "192.168.1.42"}
    executor, _statusbar, _panel = _build(
        main_mod,
        tmp_path,
        sent,
        connected=lambda: True,
        address=lambda: address["value"],
    )
    executor.execute(Action.QR)  # up, with the address it has now
    executor.execute(Action.QR)  # down
    address["value"] = "10.0.0.9"
    executor.execute(Action.QR)  # up again, after moving networks
    assert shown == ["http://192.168.1.42:8081", "http://10.0.0.9:8081"]
    assert len(sent) == 3  # push, remove, push


def test_the_wiring_hides_fims_default_info_line(tmp_path, sent, monkeypatch):
    from input.phrame_input import __main__ as main_mod

    monkeypatch.setattr(main_mod, "Statusbar", _QuietStatusbar)
    _executor, statusbar, _panel = _build(main_mod, tmp_path, sent)
    assert statusbar.hidden is True
