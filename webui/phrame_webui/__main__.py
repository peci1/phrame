"""Entry point for the phrame user-facing web UI (``python -m webui.phrame_webui``).

Runs as the ``phrame`` service user (see ``phrame-webui.service``). It builds the
engine REST client and serves the phone UI on its own port.
"""

from __future__ import annotations

import argparse
import logging
import sys

from .engine import EngineClient
from .server import DEFAULT_HOST, DEFAULT_PORT, Popup, make_server
from .shares import Shares
from .sources import Sources
from .wifi import Wifi

# The panel's statusbar. Shared with the input daemon on purpose: it is the one
# piece of the frame that knows how fim's console encoding and socket work, and
# an action taken from the phone has to say the same thing on the panel as the
# same action taken from a button. `server.py` stays free of it (it takes a
# plain callable) so the HTTP layer remains testable without the panel.
try:
    from input.phrame_input.statusbar import Statusbar
except ImportError:  # pragma: no cover - the UI runs without the input daemon
    Statusbar = None  # type: ignore[assignment, misc]

logger = logging.getLogger("phrame_webui")

# The file the engine links the shown photo into (the engine service's
# WorkingDirectory plus photo_convert_filename); the same file fim displays.
DEFAULT_PHOTO = "/var/lib/phrame/data/photo.jpg"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="phrame user-facing web UI")
    parser.add_argument("--host", default=DEFAULT_HOST, help="bind address (default: %(default)s)")
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help="port (default: %(default)s)"
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8080",
        help="base URL of the engine REST API (default: %(default)s)",
    )
    parser.add_argument(
        "--photo",
        default=DEFAULT_PHOTO,
        help="path of the shown photo to serve (default: %(default)s)",
    )
    parser.add_argument(
        "--status-file",
        default=None,
        help="the engine's status file, holding the real play/pause state "
        "(default: $PHRAME_SERVICE_STATUS or /run/epiframe/status.json)",
    )
    parser.add_argument(
        "--no-popup",
        action="store_true",
        help="do not show actions on the panel's statusbar",
    )
    parser.add_argument(
        "--index",
        default=None,
        help="the engine's photo index the Sources tab reads (default: "
        "$PHRAME_PHOTO_INDEX or /var/lib/phrame/data/photos.db)",
    )
    arguments = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    slideshow = EngineClient(arguments.base_url, status_file=arguments.status_file)
    wifi = Wifi()
    sources = Sources(arguments.index)
    # the same client the slideshow is driven through: adding or removing a
    # source is a settings change, and the engine owns its configuration file
    shares = Shares(slideshow, index=arguments.index)
    popup = _panel_popup() if not arguments.no_popup else None
    httpd = make_server(
        slideshow, arguments.photo, wifi, arguments.host, arguments.port, popup, sources, shares
    )
    logger.info(
        "phrame web UI serving on http://%s:%s (engine %s, photo %s, panel %s, index %s)",
        arguments.host,
        arguments.port,
        arguments.base_url,
        arguments.photo,
        "on" if popup else "off",
        sources.index_path(),
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def _panel_popup() -> Popup | None:
    """A callable putting a message on the panel, or ``None`` without one.

    The statusbar retries a couple of times and never raises, so an action from
    the phone is never failed by a panel that is busy or down.
    """
    if Statusbar is None:
        logger.info("the input daemon's statusbar module is unavailable; no panel popups")
        return None
    statusbar = Statusbar()
    statusbar.hide_default()
    return statusbar.show


if __name__ == "__main__":
    sys.exit(main())
