"""Panel output for provisioning: QR codes on the frame's own screen.

The provisioning service runs as root, so ``fbi`` runs directly (no sudoers
rule needed, unlike the engine). The invocation mirrors the engine's patched
one (patch 0011): stop the previous viewer, then show the rendered PNG on the
framebuffer device when there is one. The PNG is written under ``/run`` (tmpfs)
-- provisioning renders on every AP raise and the SD card should not wear for
it (ADR 0018).

QR payloads are whatever the state machine hands :meth:`Panel.show`; when the
payload is a WiFi setup code (``WIFI:S:...;;``) the panel also draws the SSID
and password as text, so the owner can join the access point by hand if the
scan fails, plus a hint line for the portal address.
"""

from __future__ import annotations

import io
import logging
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import segno
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)

PANEL_SIZE = (1024, 600)  # the frame's panel (config.cfg image_width/height)
FB_DEVICE = "/dev/fb0"
VIEWER = "fbi"
TTY = 1
RUN_DIR = Path("/run/phrame-provision")
# QR target: about half the panel height; the scale is derived from the
# symbol's module count so the quiet zone always fits.
QR_TARGET_PX = 300
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)


def default_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def default_spawn(argv: list[str]) -> None:
    # The viewer keeps showing the image after the service exits; the
    # framebuffer keeps the last drawn frame regardless.
    subprocess.Popen(  # noqa: S603 - fixed argv built by this module
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def parse_wifi(text: str) -> tuple[str, str] | None:
    """Extract ``(ssid, password)`` from a ``WIFI:S:...;;`` setup code.

    Returns None for anything else (a plain URL, for instance). WIFI escapes
    (``\\``, ``\\;``, ``\\:``, ``\\,``) are undone in the two fields we use.
    """
    if not text.startswith("WIFI:"):
        return None
    body = text[len("WIFI:") :]
    fields: dict[str, str] = {}
    current = ""
    escaped = False
    for char in body:
        if escaped:
            current += char
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ";":
            fields.setdefault(current.split(":", 1)[0], current.split(":", 1)[-1])
            current = ""
        else:
            current += char
    ssid = fields.get("S")
    if ssid is None:
        return None
    return ssid, fields.get("P", "")


def _load_font(size: int) -> Any:
    # FreeTypeFont when a TTF is available, the bitmap default otherwise;
    # both draw.text accepts, and Pillow's stubs do not share a base type.
    for candidate in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def render(
    text: str,
    path: Path,
    *,
    size: tuple[int, int] = PANEL_SIZE,
    hints: tuple[str, ...] = (),
) -> Path:
    """Render ``text`` as a centered QR on a black canvas; return ``path``.

    WiFi setup codes get their SSID/password drawn below the code; every other
    payload gets the payload itself as a caption. ``hints`` are extra lines
    (the portal address, for instance).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Image.new("RGB", size, (0, 0, 0))
    qr = segno.make(text)
    modules = qr.symbol_size()[0]
    scale = max(1, QR_TARGET_PX // modules)
    buffer = io.BytesIO()
    qr.save(buffer, kind="png", scale=scale)
    buffer.seek(0)
    qr_image = Image.open(buffer).convert("RGB")

    width, height = size
    lines = []
    wifi = parse_wifi(text)
    if wifi:
        ssid, password = wifi
        lines = [f'Wi-Fi "{ssid}"', f"password: {password or '(open)'}", *hints]
    else:
        lines = [text, *hints]
    font = _load_font(max(16, height // 22))
    caption_height = len(lines) * int(font.size * 1.4) if hasattr(font, "size") else len(lines) * 20
    qr_top = max(0, (height - caption_height - qr_image.height) // 2 - caption_height // 4)
    canvas.paste(qr_image, ((width - qr_image.width) // 2, qr_top))
    draw = ImageDraw.Draw(canvas)
    y = qr_top + qr_image.height + height // 30
    for line in lines:
        box = draw.textbbox((0, 0), line, font=font)
        x = (width - (box[2] - box[0])) // 2
        draw.text((x, y), line, font=font, fill=(255, 255, 255))
        y += int(font.size * 1.4) if hasattr(font, "size") else 20
    canvas.save(path, format="PNG")
    return path


def render_blank(path: Path, *, size: tuple[int, int] = PANEL_SIZE) -> Path:
    """A fully black canvas -- what :meth:`Panel.clear` shows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (0, 0, 0)).save(path, format="PNG")
    return path


class Panel:
    """Renders and shows provisioning images on the panel via ``fbi``."""

    def __init__(
        self,
        *,
        runner: Callable[[list[str]], object] = default_runner,
        spawn: Callable[[list[str]], object] = default_spawn,
        size: tuple[int, int] = PANEL_SIZE,
        tty: int = TTY,
        fb_device: str | None = FB_DEVICE,
        directory: Path = RUN_DIR,
        viewer: str = VIEWER,
    ) -> None:
        self._runner = runner
        self._spawn = spawn
        self._size = size
        self._tty = tty
        self._fb_device = fb_device
        self._directory = Path(directory)
        self._viewer = viewer

    def show(self, text: str, hints: tuple[str, ...] = ()) -> None:
        """Render ``text`` as a QR and show it until the next change."""
        path = render(text, self._directory / "panel.png", size=self._size, hints=hints)
        self._display(path)

    def clear(self) -> None:
        """Blank the panel (used when provisioning ends without a web-UI QR)."""
        self._display(render_blank(self._directory / "panel.png", size=self._size))

    def _display(self, path: Path) -> None:
        # The previous fbi keeps running (it shows the old image), stop it
        # first -- the same handoff the engine's display does. pkill exits 1
        # when nothing matched, which is normal here.
        self._runner(["pkill", "-KILL", "-x", self._viewer])
        argv = [self._viewer]
        if self._fb_device:
            argv += ["-d", self._fb_device]
        argv += ["-vt", str(self._tty), "-noverbose", "-a", str(path)]
        self._spawn(argv)
