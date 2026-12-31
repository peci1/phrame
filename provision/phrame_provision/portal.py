"""The captive portal (``provision/phrame_provision/portal.py``).

A small stdlib ``http.server`` application on the access point (NetworkManager
shared mode puts the AP at 10.42.0.1 and runs the DHCP/DNS for it, so every
name the owner's phone resolves lands on this server and the OS captive-portal
check opens the form by itself). The server binds all interfaces: during
provisioning the AP is the only network up, and a socket bound to the AP
address would die with the address when a failed connect attempt drops the AP.

Routes:

``GET /``            the credentials form (with the scanned networks offered)
``POST /connect``    queue the submitted credentials for the state machine
``GET /status``      JSON the post-submit page polls for the outcome
any other ``GET``    302 to ``/`` -- what makes iOS/Android pop the portal

Credentials cross from the request threads to the state machine thread through
a queue; :meth:`Portal.wait_for_credentials` blocks the state machine on it.
The server runs in a daemon thread and needs nothing but the standard library.
"""

from __future__ import annotations

import html
import json
import logging
import queue
import threading
from collections.abc import Callable, Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

logger = logging.getLogger(__name__)

# provision/phrame_provision/portal.py -> provision/templates
TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"


class Portal:
    """The captive portal, with the template directory and network list injected."""

    def __init__(
        self,
        *,
        host: str = "0.0.0.0",
        port: int = 80,
        template_dir: Path = TEMPLATE_DIR,
        networks: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        # networks: a zero-argument callable returning the SSIDs to suggest.
        self._host = host
        self._port = port
        self._networks: Callable[[], Iterable[str]] = (
            networks if networks is not None else lambda: []
        )
        self._template_dir = Path(template_dir)
        self._credentials: queue.Queue[tuple[str, str]] = queue.Queue()
        self._status = "waiting"
        self._message = ""
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------- lifecycle

    def start(self) -> None:
        """Serve in a daemon thread; raises on a bind failure."""
        if self._server is not None:
            return
        handler = _make_handler(self)
        self._server = ThreadingHTTPServer((self._host, self._port), handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="phrame-portal",
            daemon=True,
        )
        self._thread.start()
        logger.info("captive portal listening on %s:%d", self._host, self._port)

    def stop(self) -> None:
        """Stop serving; safe to call when never started or already stopped."""
        server, thread, self._server, self._thread = (
            self._server,
            self._thread,
            None,
            None,
        )
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=5)

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    @property
    def bound_port(self) -> int:
        """The port actually bound (``port`` when fixed, the OS choice for 0)."""
        if self._server is not None:
            return int(self._server.server_address[1])
        return self._port

    # ------------------------------------------------------------ credentials

    def wait_for_credentials(self, timeout: float | None = None) -> tuple[str, str] | None:
        """Block until the form is submitted; None on timeout.

        The state machine calls this once per portal visit; after a failed
        connect attempt it is called again for the next attempt.
        """
        try:
            return self._credentials.get(timeout=timeout)
        except queue.Empty:
            return None

    def submit(self, ssid: str, password: str) -> None:
        """Hand credentials from a request thread to the state machine."""
        with self._lock:
            self._status = "connecting"
            self._message = f"Connecting to {ssid}..."
        self._credentials.put((ssid, password))

    # ---------------------------------------------------------------- status

    def set_status(self, state: str, message: str = "") -> None:
        with self._lock:
            self._status = state
            self._message = message

    def status_json(self) -> str:
        with self._lock:
            return json.dumps({"state": self._status, "message": self._message})

    # -------------------------------------------------------------- rendering

    def render_form(self) -> bytes:
        """The credentials form, with the scanned networks as suggestions."""
        template = (self._template_dir / "portal.html").read_text(encoding="utf-8")
        options = "".join(
            f'<option value="{html.escape(ssid, quote=True)}">' for ssid in self._networks()
        )
        return template.replace("{{NETWORK_OPTIONS}}", options).encode("utf-8")

    def render_status_page(self) -> bytes:
        return (self._template_dir / "status.html").read_text(encoding="utf-8").encode("utf-8")


def _make_handler(portal: Portal) -> type[BaseHTTPRequestHandler]:
    """Build the request handler bound to one :class:`Portal` instance."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "phrame-provision"

        def log_message(self, fmt: str, *args: object) -> None:
            logger.debug("portal: " + fmt, *args)

        def do_GET(self) -> None:  # noqa: N802 - stdlib naming
            path = self.path.split("?", 1)[0]
            if path == "/":
                self._respond(200, "text/html; charset=utf-8", portal.render_form())
            elif path == "/status":
                self._respond(200, "application/json", portal.status_json().encode())
            else:
                # Captive-portal probes (Android /generate_204, iOS
                # /hotspot-detect.html, ...) and typos: send them to the form.
                self._respond(302, "text/plain", b"", location="/")

        def do_POST(self) -> None:  # noqa: N802 - stdlib naming
            if self.path.split("?", 1)[0] != "/connect":
                self._respond(302, "text/plain", b"", location="/")
                return
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = self.rfile.read(length).decode("utf-8", errors="replace")
            fields = parse_qs(body)
            ssid = (fields.get("ssid") or [""])[0].strip()
            password = (fields.get("password") or [""])[0]
            if not ssid:
                self._respond(302, "text/plain", b"", location="/?error=empty-ssid")
                return
            portal.submit(ssid, password)
            self._respond(200, "text/html; charset=utf-8", portal.render_status_page())

        def _respond(
            self,
            code: int,
            content_type: str,
            body: bytes,
            location: str | None = None,
        ) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if location is not None:
                self.send_header("Location", location)
            self.end_headers()
            if body:
                self.wfile.write(body)

    return Handler
