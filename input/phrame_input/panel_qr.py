"""The web-UI QR code on the frame's own panel (``panel_qr.py``).

The owner stands in front of the frame with a phone and wants the address of the
simplified web UI. A QR of it on the panel is the whole interaction -- no
keyboard, no reading an IP off the screen.

The panel is owned by the resident ``fim``, which was started with the single
shown photo. The original frames showed a popup by *pushing* a second file onto
fim's list and jumping to it, and taking it off again to come back
(``legacy/slideshow.py``: ``add_file`` + ``last`` / ``remove_file``); this does
the same over fim's command socket, so no viewer is started and the photo comes
back exactly as it was. The engine only ever sends ``reload``, which re-reads
fim's *current* file, so while the QR is up a photo change reloads the QR and
the photo appears when the popup goes away -- harmless, and the popup is
therefore also removed on a timer rather than waiting for anyone.

The image is rendered under ``/dev/shm`` (tmpfs): the button may be pressed
repeatedly and the SD card should not wear for it (ADR 0018). ``/run`` would be
the obvious tmpfs but is root-owned, and this daemon runs unprivileged -- the
same choice the ordering plugin's state file makes.
"""

from __future__ import annotations

import logging
import socket
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PANEL_SIZE = (1024, 600)  # the frame's panel (config.cfg image_width/height)
RUN_DIR = Path("/dev/shm/phrame-panel-qr")
# how long the QR stays up on its own; a press while it is up takes it down
TIMEOUT = 60.0
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)
# fim serves one connection at a time and the engine connects to the same
# socket; retry briefly rather than dropping the command
CONNECT_TIMEOUT = 1.0
RETRIES = 20
RETRY_DELAY = 0.05


def render_qr(url: str, path: Path, network: str | None = None) -> Path:
    """Draw ``url`` as a QR with the address under it, at the panel's size.

    ``network``, when given, is the Wi-Fi network the frame is connected to;
    it is drawn as a second line under the address (the owner asked which
    network the QR belongs to, 2026-12-31).

    The symbol is drawn at the smallest scale and then enlarged with NEAREST, so
    its modules stay crisp squares however long the address is; the scale follows
    from the rendered symbol, so the quiet zone always fits the panel.
    """
    import segno  # noqa: PLC0415 - slow import, only when the key is pressed
    from PIL import Image, ImageDraw
    from PIL.Image import Resampling

    width, height = PANEL_SIZE
    image = Image.new("RGB", (width, height), "black")
    draw = ImageDraw.Draw(image)

    target = int(height * 0.55)
    with tempfile.TemporaryDirectory() as work:
        raw = Path(work) / "symbol.png"
        segno.make(url, error="m").save(str(raw), scale=1, border=2, kind="png")
        with Image.open(raw) as drawn:
            scale = max(1, target // drawn.width)
            symbol = drawn.convert("RGB").resize(
                (drawn.width * scale, drawn.height * scale), Resampling.NEAREST
            )
    image.paste(symbol, ((width - symbol.width) // 2, int(height * 0.10)))

    font = _font(max(20, height // 24))
    for text, y in ((url, 0.78), (network, 0.90)):
        if not text:
            continue
        box = draw.textbbox((0, 0), text, font=font)
        draw.text(
            ((width - (box[2] - box[0])) // 2, int(height * y)), text, font=font, fill="white"
        )
    image.save(path)
    return path


def _font(size: int) -> Any:
    from PIL import ImageFont  # noqa: PLC0415 - see render_qr

    for candidate in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


class PanelQr:
    """Shows and hides a QR of ``url`` on the panel through fim.

    :meth:`toggle` is what a button press runs: up becomes down and down
    becomes up, so the same key dismisses it. Every command is a fire-and-forget
    socket write; a fim that cannot be reached is logged and skipped, because a
    missing QR must never take the input daemon down.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9999,
        *,
        url_provider: Callable[[], str | None] | None = None,
        network_provider: Callable[[], str | None] | None = None,
        timeout: float = TIMEOUT,
        directory: Path | None = None,
        connect: Callable[..., Any] = socket.create_connection,
    ) -> None:
        self._host = host
        self._port = port
        self._url_provider = url_provider or (lambda: None)
        # the connected Wi-Fi network's name, drawn under the address when known
        self._network_provider = network_provider or (lambda: None)
        self._timeout = timeout
        self._directory = directory or RUN_DIR
        self._connect = connect
        self._shown = False
        self._timer: threading.Timer | None = None

    @property
    def shown(self) -> bool:
        return self._shown

    def toggle(self) -> None:
        """Show the QR when it is down, take it down when it is up."""
        if self._shown:
            self.hide()
            return
        url = self._url_provider()
        if not url:
            logger.info("QR pressed but the frame has no address; nothing to show")
            return
        shown_file = self._directory / "qr.jpg"
        try:
            self._directory.mkdir(parents=True, exist_ok=True)
            render_qr(url, shown_file, network=self._network_provider())
        except Exception:  # noqa: BLE001 - a render failure is not fatal
            logger.exception("could not render the web-UI QR")
            return
        # the original's popup: push the file onto fim's list, then jump to it
        self._send(f"list 'push' '{shown_file}'; $;")
        self._shown = True
        self._reschedule_hide()

    def hide(self) -> None:
        """Take the QR off the panel and let fim re-read the photo."""
        self._cancel_hide()
        if not self._shown:
            return
        # remove the pushed file, then force fim to redraw what is left
        self._send("list 'remove'; reload 1;")
        self._shown = False

    def close(self) -> None:
        self._cancel_hide()

    # -- internals ---------------------------------------------------------

    def _reschedule_hide(self) -> None:
        self._cancel_hide()
        timer = threading.Timer(self._timeout, self.hide)
        timer.daemon = True  # never keep the process alive
        self._timer = timer
        timer.start()

    def _cancel_hide(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _send(self, command: str) -> None:
        for attempt in range(RETRIES):
            try:
                with self._connect((self._host, self._port), timeout=CONNECT_TIMEOUT) as connection:
                    connection.sendall(command.encode())
                return
            except OSError:
                if attempt + 1 < RETRIES:
                    time.sleep(RETRY_DELAY)
        logger.warning("fim unreachable at %s:%s; QR not shown", self._host, self._port)
