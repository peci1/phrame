"""Panel QR rendering and the fbi handoff (``provision/phrame_provision/panel.py``).

Rendering is checked for real (segno + Pillow are host dependencies too): the
output is a panel-sized PNG with a QR on it. The viewer invocation is checked
by argv so the exact command the frame runs is pinned.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from provision.phrame_provision import panel as mod
from provision.phrame_provision.panel import Panel, parse_wifi, render, render_blank


class TestParseWifi:
    def test_setup_code(self) -> None:
        assert parse_wifi("WIFI:S:phrame-setup;T:WPA;P:deadbeef;;") == ("phrame-setup", "deadbeef")

    def test_open_network(self) -> None:
        assert parse_wifi("WIFI:S:guest;;") == ("guest", "")

    def test_escaped_semicolon_in_ssid(self) -> None:
        assert parse_wifi("WIFI:S:my\\;net;T::;;") == ("my;net", "")

    def test_plain_url_is_not_a_wifi_code(self) -> None:
        assert parse_wifi("http://192.168.1.50:8080/") is None

    def test_wifi_without_ssid(self) -> None:
        assert parse_wifi("WIFI:T:WPA;;") is None


class TestRender:
    def test_renders_a_panel_sized_png_with_a_qr(self, tmp_path: Path) -> None:
        path = render("WIFI:S:phrame-setup;T:WPA;P:deadbeef;;", tmp_path / "panel.png")
        assert path.exists()
        image = Image.open(path)
        assert image.size == mod.PANEL_SIZE
        # The QR's white quiet zone must survive: the canvas holds both the
        # black background and the white modules.
        pixels = set(image.convert("L").tobytes())
        assert 255 in pixels and 0 in pixels

    def test_caption_lines_are_drawn(self, tmp_path: Path) -> None:
        # A WiFi code draws SSID/password; a URL draws the URL itself. Both
        # must not crash and must stay within the panel.
        render("http://192.168.1.50:8080/", tmp_path / "a.png", hints=("portal: http://10.42.0.1",))
        render("WIFI:S:x;T::;;", tmp_path / "b.png")
        assert (tmp_path / "a.png").exists() and (tmp_path / "b.png").exists()

    def test_blank_is_fully_black(self, tmp_path: Path) -> None:
        path = render_blank(tmp_path / "blank.png", size=(64, 32))
        assert set(Image.open(path).convert("RGB").tobytes()) == {0}


class TestPanel:
    def make(
        self, tmp_path: Path, fb_device: str | None = "/dev/fb0"
    ) -> tuple[Panel, list[list[str]], list[list[str]]]:
        pkilled: list[list[str]] = []
        spawned: list[list[str]] = []
        panel = Panel(
            runner=pkilled.append,
            spawn=spawned.append,
            directory=tmp_path,
            fb_device=fb_device,
        )
        return panel, pkilled, spawned

    def test_show_stops_the_old_viewer_then_shows(self, tmp_path: Path) -> None:
        panel, pkilled, spawned = self.make(tmp_path)
        panel.show("WIFI:S:phrame-setup;T:WPA;P:deadbeef;;")
        assert pkilled == [["pkill", "-KILL", "-x", "fbi"]]
        assert spawned == [
            [
                "fbi",
                "-d",
                "/dev/fb0",
                "-vt",
                "1",
                "-noverbose",
                "-a",
                str(tmp_path / "panel.png"),
            ]
        ]
        assert (tmp_path / "panel.png").exists()

    def test_without_a_framebuffer_device_the_flag_is_omitted(self, tmp_path: Path) -> None:
        panel, _pkill, spawned = self.make(tmp_path, fb_device=None)
        panel.show("http://example.invalid/")
        assert "-d" not in spawned[0]

    def test_clear_shows_a_black_canvas(self, tmp_path: Path) -> None:
        panel, _pkill, spawned = self.make(tmp_path)
        panel.clear()
        assert (tmp_path / "panel.png").exists()
        assert set(Image.open(tmp_path / "panel.png").convert("RGB").tobytes()) == {0}
        assert spawned[0][-1] == str(tmp_path / "panel.png")


def test_module_defaults_point_at_the_product_layout() -> None:
    assert Path("/run/phrame-provision") == mod.RUN_DIR  # tmpfs: no SD wear (ADR 0018)
    assert mod.VIEWER == "fbi"
