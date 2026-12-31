"""Entry point: device profile + input backend + REST executor -> the loop.

Wires the hardware-free :func:`~input.phrame_input.daemon.run_all` to a real
frame: it loads the device profile (``profile.yaml``, see
``profile.example.yaml``), builds one input backend per profile entry (the
frames carry both the TPhat button board and a touch screen; ``backend`` is a
name or a list), builds the :class:`~input.phrame_input.rest.RestExecutor`
that calls the engine's REST API, and runs the event loop. This is the piece
that can only be verified on the frame -- it needs the physical board and a
running engine -- while the routing around it is unit-tested on the host.

Run as ``python -m phrame_input`` with the directory holding this package and
the hardware libraries (``touchphat`` / ``cap1xxx`` / ``smbus``) on
``PYTHONPATH``.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

import yaml

from .backend import TouchBackend, TPhatBackend
from .connection import connected_ssid
from .daemon import InputBackend, run_all
from .feedback import FeedbackExecutor
from .panel_qr import PanelQr
from .profile import Backend, DeviceProfile
from .rest import RestExecutor
from .statusbar import Statusbar

logger = logging.getLogger("phrame_input")


def load_profile(path: Path) -> DeviceProfile:
    """Read the device profile YAML; a bad file raises from the constructors."""
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    return DeviceProfile.from_dict(data)


def build_backends(profile: DeviceProfile) -> list[InputBackend]:
    """One backend per profile entry; the hardware libraries load lazily.

    The frames carry both the TPhat button board and a touch screen, so the
    profile lists both (``backend: [tphat, touch]``) and both run at the same
    time -- their keys (buttons vs zone names) never collide.
    """
    backends: list[InputBackend] = []
    for name in profile.backends:
        if name is Backend.TPHAT:
            backends.append(TPhatBackend())
        else:
            backends.append(TouchBackend(device=profile.touch_device))
    return backends


def build_control_plane(
    base_url: str,
    fim_host: str,
    fim_port: int,
    *,
    slideshow: dict[str, Any] | None = None,
    panel: dict[str, Any] | None = None,
) -> tuple[FeedbackExecutor, Statusbar, PanelQr]:
    """The statusbar, the engine REST executor and the panel QR, wired together.

    Kept out of ``main()`` so the wiring itself is unit-testable. The QR popup
    must know the frame's address to encode, and that knowledge lives on the
    REST executor (:meth:`~.rest.RestExecutor.web_ui_url`) -- so the executor
    is built first and handed to the popup as its URL provider. Wiring this up
    was once forgotten: the key then logged "the frame has no address" even on
    a connected frame, because the popup kept its empty default provider.
    """
    statusbar = Statusbar(fim_host, fim_port)
    # Hide fim's default info line (resolution / filename) at startup so only
    # intentional popups ever show.
    statusbar.hide_default()
    executor = RestExecutor(base_url, **(slideshow or {}))
    # The popup also names the connected network under the address (the owner
    # asked which network the QR belongs to, 2026-12-31).
    panel_qr = PanelQr(
        fim_host,
        fim_port,
        url_provider=executor.web_ui_url,
        network_provider=connected_ssid,
        **(panel or {}),
    )
    executor.show_qr = panel_qr.toggle
    return FeedbackExecutor(executor, statusbar), statusbar, panel_qr


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="phrame input daemon")
    parser.add_argument(
        "--profile",
        type=Path,
        default=Path("profile.yaml"),
        help="device profile YAML (default: ./profile.yaml)",
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8080",
        help="base URL of the engine REST API (default: %(default)s)",
    )
    parser.add_argument(
        "--fim-host",
        default="127.0.0.1",
        help="host of the fim statusbar command socket (default: %(default)s)",
    )
    parser.add_argument(
        "--fim-port",
        type=int,
        default=9999,
        help="port of the fim statusbar command socket (default: %(default)s)",
    )
    arguments = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    profile = load_profile(arguments.profile)
    backends = build_backends(profile)
    # The statusbar popups are the input daemon's feedback layer (the engine
    # sends fim only `reload`); the QR key shows a QR of the web UI the same
    # way: a second file pushed onto fim's list, then taken off again.
    executor, statusbar, panel_qr = build_control_plane(
        arguments.base_url, arguments.fim_host, arguments.fim_port
    )
    logger.info(
        "input daemon starting: backends=%s bindings=%s base_url=%s",
        [name.value for name in profile.backends],
        {key: action.value for key, action in profile.bindings.items()},
        arguments.base_url,
    )
    try:
        run_all(profile, backends=backends, executor=executor)
    finally:
        panel_qr.close()
        statusbar.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
