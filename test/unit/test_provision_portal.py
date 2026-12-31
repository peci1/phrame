"""The captive portal (``provision/phrame_provision/portal.py``).

Runs the real stdlib server on an ephemeral localhost port and drives it with
plain HTTP requests -- the only thing that needs the frame is the access point
itself. ``http.client`` (not ``urllib.request``) so redirects come back as
responses instead of being followed or raised.
"""

from __future__ import annotations

import http.client
import json
import threading
import urllib.parse
from pathlib import Path

import pytest

from provision.phrame_provision.portal import Portal

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "provision" / "templates"


class Response:
    def __init__(self, status: int, headers: http.client.HTTPMessage, body: bytes):
        self.status = status
        self.headers = headers
        self.body = body

    @property
    def location(self) -> str | None:
        return self.headers.get("Location")

    @property
    def text(self) -> str:
        return self.body.decode()


def request(portal: Portal, method: str, path: str, body: bytes | None = None) -> Response:
    conn = http.client.HTTPConnection("127.0.0.1", portal.bound_port, timeout=5)
    try:
        conn.request(method, path, body=body)
        raw = conn.getresponse()
        return Response(raw.status, raw.headers, raw.read())
    finally:
        conn.close()


@pytest.fixture()
def portal():
    portal = Portal(
        host="127.0.0.1",
        port=0,
        template_dir=TEMPLATE_DIR,
        networks=lambda: ["Home", "Café & Bar"],
    )
    portal.start()
    yield portal
    portal.stop()


def post_form(portal: Portal, data: dict[str, str]) -> Response:
    return request(portal, "POST", "/connect", body=urllib.parse.urlencode(data).encode())


class TestRoutes:
    def test_form_lists_the_scanned_networks_escaped(self, portal: Portal) -> None:
        response = request(portal, "GET", "/")
        assert response.status == 200
        assert '<option value="Home">' in response.text
        assert '<option value="Café &amp; Bar">' in response.text
        assert 'name="ssid"' in response.text
        assert 'name="password"' in response.text

    def test_captive_probes_redirect_to_the_form(self, portal: Portal) -> None:
        # Android's /generate_204 must NOT get a 204 back (that would mean
        # "no portal"); every unknown path sends the phone to the form.
        for probe in ("/generate_204", "/hotspot-detect.html", "/whatever"):
            response = request(portal, "GET", probe)
            assert response.status == 302
            assert response.location == "/"

    def test_post_connect_queues_the_credentials(self, portal: Portal) -> None:
        response = post_form(portal, {"ssid": "home", "password": "pw"})
        assert response.status == 200
        assert "Connecting" in response.text
        assert portal.wait_for_credentials(timeout=1) == ("home", "pw")

    def test_post_connect_empty_ssid_is_rejected(self, portal: Portal) -> None:
        response = post_form(portal, {"ssid": "  ", "password": "pw"})
        assert response.status == 302
        assert response.location == "/?error=empty-ssid"
        assert portal.wait_for_credentials(timeout=0.05) is None

    def test_wait_for_credentials_times_out(self, portal: Portal) -> None:
        assert portal.wait_for_credentials(timeout=0.05) is None

    def test_status_reports_the_current_state(self, portal: Portal) -> None:
        portal.set_status("failed", "wrong password")
        response = request(portal, "GET", "/status")
        assert json.loads(response.body) == {"state": "failed", "message": "wrong password"}

    def test_submit_sets_connecting_status(self, portal: Portal) -> None:
        portal.submit("home", "pw")
        assert json.loads(portal.status_json())["state"] == "connecting"


class TestLifecycle:
    def test_stop_is_safe_when_never_started(self) -> None:
        Portal(host="127.0.0.1", port=0).stop()  # must not raise

    def test_stop_is_idempotent(self, portal: Portal) -> None:
        portal.stop()
        portal.stop()  # must not raise

    def test_restart_after_stop(self, portal: Portal) -> None:
        first = portal.bound_port
        portal.stop()
        restarted = Portal(host="127.0.0.1", port=first, template_dir=TEMPLATE_DIR)
        restarted.start()
        assert request(restarted, "GET", "/").status == 200
        restarted.stop()

    def test_concurrent_submissions_all_arrive(self, portal: Portal) -> None:
        def submit(i: int) -> None:
            portal.submit(f"net{i}", "pw")

        threads = [threading.Thread(target=submit, args=(i,)) for i in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        got = {portal.wait_for_credentials(timeout=1) for _ in range(5)}
        assert got == {(f"net{i}", "pw") for i in range(5)}
