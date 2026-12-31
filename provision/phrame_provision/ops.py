"""The real :class:`~provision.phrame_provision.operations.Operations` implementation.

Wires the state machine's seams to the frame's hardware: ``nmcli`` for the
access point and Wi-Fi connections, the stdlib captive portal for credentials,
``segno``/Pillow rendering plus ``fbi`` for the panel, and ``systemctl`` for
the handoff. Two payload conventions are worth spelling out because the state
machine treats both strings as opaque:

* ``portal_url()`` returns a **WiFi setup code** (``WIFI:S:...;;``), not a
  bare URL: the owner's phone must join the access point before it can reach
  the portal, and scanning a setup code joins it -- after which the access
  point's own DNS (the dnsmasq :mod:`~.nmcli` runs, which resolves every name
  to the portal) makes the phone's captive-portal check open the form. The
  panel draws the SSID and password as text underneath, so the access point
  can also be joined by hand.
* ``lan_ip()`` returns the address **with the phone web app's port**
  (``1.2.3.4:8081``): the state machine formats the final QR as
  ``http://{address}/``. It is the simplified web app the owner uses from the
  phone (``webui/phrame_webui``), not the engine's own WebUI on 8080.

The network check waits a bounded time for the frame's Wi-Fi to be *configured*
at boot: on a first boot the profile can arrive from cloud-init or a boot-
partition network-config a few seconds after this service starts, and a frame
misread as unprovisioned would lose its network to an access point. The
automatic access point is raised only for a frame with no Wi-Fi configured at
all -- a configured-but-currently-unreachable network is left alone (the owner
re-provisions with the Wifi key).
"""

from __future__ import annotations

import logging
import secrets
import subprocess
import time
from collections.abc import Callable

from .nmcli import Nmcli, NmcliError
from .panel import Panel
from .portal import Portal

logger = logging.getLogger(__name__)

AP_SSID = "phrame-setup"
# NetworkManager shared mode's default AP address; the portal listens on all
# interfaces, but this is the address the owner types if the captive-portal
# check does not open the form by itself.
PORTAL_HOST = "10.42.0.1"
PORTAL_PORT = 80
ENGINE_UNIT = "phrame-engine.service"
# The phone web app's port (webui/phrame_webui/server.py's DEFAULT_PORT, which
# phrame-webui.service does not override). The final QR after a successful
# connection points at it -- the engine's own WebUI on 8080 is not the app the
# owner opens (2026-12-31 finding).
WEBAPP_PORT = 8081
# How long the boot-time network check waits for NetworkManager to associate.
NETWORK_WAIT = 45.0
NETWORK_POLL = 3.0
# How long the portal waits for the owner before giving up (per visit).
PORTAL_TIMEOUT = 600.0

Sleep = Callable[[float], None]
Monotonic = Callable[[], float]
CommandRunner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


class LinuxOperations:
    """Production :class:`Operations` over nmcli, the portal, the panel and systemctl."""

    def __init__(
        self,
        *,
        nm: Nmcli | None = None,
        portal: Portal | None = None,
        panel: Panel | None = None,
        ap_ssid: str = AP_SSID,
        ap_password: str | None = None,
        portal_host: str = PORTAL_HOST,
        engine_unit: str = ENGINE_UNIT,
        network_wait: float = NETWORK_WAIT,
        network_poll: float = NETWORK_POLL,
        portal_timeout: float = PORTAL_TIMEOUT,
        force_ap: bool = False,
        sleep: Sleep = time.sleep,
        monotonic: Monotonic = time.monotonic,
        run_command: CommandRunner = subprocess.run,
    ) -> None:
        self._nm = nm if nm is not None else Nmcli()
        self._portal = portal if portal is not None else Portal(networks=self._nm.scan)
        self._panel = panel if panel is not None else Panel()
        self._ap_ssid = ap_ssid
        # A fresh password per run: it only ever travels in the QR on the
        # frame's own panel, and it stays stable across retries within the run
        # so the owner's phone keeps its join after a failed attempt.
        self._ap_password = ap_password if ap_password is not None else secrets.token_hex(8)
        self._portal_host = portal_host
        self._engine_unit = engine_unit
        self._network_wait = network_wait
        self._network_poll = network_poll
        self._portal_timeout = portal_timeout
        self._force_ap = force_ap
        self._sleep: Sleep = sleep
        self._monotonic = monotonic
        self._run_command = run_command

    # ------------------------------------------------------------ Operations

    def network_configured(self) -> bool:
        """True when the frame has a Wi-Fi network configured (or is connected).

        This is what gates the automatic access point: only a frame with no
        Wi-Fi profile *and* no association -- a factory-fresh, unprovisioned
        device -- raises one by itself. A configured-but-unreachable network
        returns True (no AP). The bounded wait gives cloud-init / the boot
        partition time to write the profile on a first boot before the frame
        is judged unprovisioned.
        """
        if self._force_ap:
            return False
        deadline = self._monotonic() + self._network_wait
        while True:
            if self._nm.wifi_configured() or self._nm.network_ready():
                return True
            if self._monotonic() >= deadline:
                return False
            self._sleep(self._network_poll)

    def portal_url(self) -> str:
        # A WiFi setup code, not a bare URL -- see the module docstring.
        return f"WIFI:S:{self._ap_ssid};T:WPA;P:{self._ap_password};;"

    def raise_ap(self) -> None:
        self._nm.raise_ap(self._ap_ssid, self._ap_password)
        self._portal.start()

    def teardown_ap(self) -> None:
        self._portal.stop()
        self._portal.set_status("waiting")
        self._nm.teardown_ap()

    def show_qr(self, text: str) -> None:
        hints: tuple[str, ...] = ()
        if text.startswith("WIFI:"):
            hints = (f"portal: http://{self._portal_host}",)
        self._panel.show(text, hints=hints)

    def clear_panel(self) -> None:
        self._panel.clear()

    def show_error(self, message: str) -> None:
        logger.warning("provisioning: %s", message)
        self._portal.set_status("failed", message)

    def wait_for_credentials(self) -> tuple[str, str] | None:
        return self._portal.wait_for_credentials(timeout=self._portal_timeout)

    def connect_wifi(self, ssid: str, password: str) -> bool:
        ok = self._nm.connect_wifi(ssid, password or None)
        if not ok:
            # The failed attempt dropped the access point (NetworkManager
            # switches the radio away from AP mode); raise it again with the
            # same credentials so the owner can reconnect and retry -- the
            # state machine returns to the portal for another attempt.
            try:
                self._nm.raise_ap(self._ap_ssid, self._ap_password)
            except NmcliError:
                logger.exception("could not re-raise the access point for a retry")
        return ok

    def start_engine(self) -> None:
        # --no-block: the engine unit is ordered after this one, so a
        # blocking start from inside it would wait for this service to exit
        # -- which cannot happen while it is blocked on the start. Queue the
        # job instead; the ordering runs the engine as soon as we exit.
        argv = ["systemctl", "start", "--no-block", self._engine_unit]
        try:
            result = self._run_command(argv)
            if result.returncode != 0:
                logger.warning("systemctl start failed: %s", result.stderr)
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("could not start the engine: %s", error)

    def lan_ip(self) -> str | None:
        ip = self._nm.lan_ip()
        if not ip:
            return None
        return f"{ip}:{WEBAPP_PORT}"
