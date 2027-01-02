"""End-to-end test of the web UI's HTTP server: it serves the Czech page and
the JSON API (photos, Wi-Fi, sources) against fake slideshow / Wi-Fi objects and
a small real photo index, so the whole HTTP stack is exercised without a frame."""

from __future__ import annotations

import json
import socket
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from webui.phrame_webui.server import WebUI, make_server
from webui.phrame_webui.shares import ShareError, Shares
from webui.phrame_webui.wifi import WifiError


class FakeSlideshow:
    def __init__(self, *, paused: bool | None = False) -> None:
        self.calls: list[str] = []
        self.interval_seconds = 300
        # what the engine's status file would report; renamed away from `paused`
        # so it does not shadow the protocol method
        self.hold_state = paused
        # set to stand in for the engine being unreachable during a redraw
        self.next_error: Exception | None = None

    def next(self) -> None:
        if self.next_error is not None:
            raise self.next_error
        self.calls.append("next")

    def previous(self) -> None:
        self.calls.append("previous")

    def toggle_hold(self) -> None:
        self.calls.append("hold")

    def interval(self) -> int:
        return self.interval_seconds

    def set_interval(self, seconds: int) -> int:
        self.calls.append(f"set_interval:{seconds}")
        self.interval_seconds = seconds
        return seconds

    def paused(self) -> bool | None:
        return self.hold_state


class FakeWifi:
    def __init__(self) -> None:
        self.connects: list[tuple[str, str, str]] = []
        self.scans = 0

    def status(self) -> dict[str, object]:
        return {"connected": True, "ssid": "HomeNet", "ip": "192.168.1.42"}

    def configured(self) -> list[dict[str, object]]:
        return [
            {"name": "HomeNet", "active": True},
            {"name": "WorkNet", "active": False},
        ]

    def scan(self, *, rescan: bool = False) -> list[dict[str, object]]:
        self.scans += 1
        self.last_rescan = rescan
        return [
            {"ssid": "HomeNet", "signal": 80, "security": "WPA2"},
            {"ssid": "OpenNet", "signal": 40, "security": ""},
        ]

    def connect(self, ssid: str, password: str, security: str = "") -> None:
        self.connects.append((ssid, password, security))
        if password == "wrong":
            raise WifiError("Secrets were not specified")


class RecordingPopup:
    """Stands in for the panel's statusbar: records what was shown."""

    def __init__(self, error: Exception | None = None) -> None:
        self.shown: list[tuple[str, float]] = []
        self.error = error

    def __call__(self, text: str, timeout: float) -> None:
        if self.error is not None:
            raise self.error
        self.shown.append((text, timeout))


@pytest.fixture
def running(tmp_path):
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"\xff\xd8\xff\xd9")
    fake = FakeSlideshow()
    wifi = FakeWifi()
    httpd = make_server(fake, str(photo), wifi, "127.0.0.1", 0)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield fake, wifi, f"http://127.0.0.1:{port}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def get(url: str):
    with urllib.request.urlopen(url, timeout=5) as response:
        return response.status, response.read(), response.headers.get("Content-Type")


def post(url: str, obj: dict):
    request = urllib.request.Request(
        url,
        data=json.dumps(obj).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.status, json.loads(response.read())


def post_expect_error(url: str, obj: dict) -> int:
    request = urllib.request.Request(
        url,
        data=json.dumps(obj).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(request, timeout=5)
    return exc.value.code


# -- the page + photos tab -------------------------------------------------


def test_page_is_czech_html(running):
    _fake, _wifi, base = running
    status, body, content_type = get(base + "/")
    assert status == 200
    assert "text/html" in content_type
    text = body.decode("utf-8")
    assert 'lang="cs"' in text
    assert "Předchozí" in text  # the previous button's Czech label
    assert "Další" in text
    assert "Wi-Fi" in text  # the Wi-Fi tab
    assert "Fotky" in text
    assert 'id="wifi-version"' in text  # the deployed-releases line


def test_a_missing_page_source_fails_loudly(monkeypatch, tmp_path):
    """The page's sources are read when the module loads, so a missing or
    unreadable file fails the daemon's start instead of answering every
    request with a 500."""
    from webui.phrame_webui import ui as ui_module

    monkeypatch.setattr(ui_module, "_TEMPLATE_DIR", tmp_path / "nowhere")
    with pytest.raises(FileNotFoundError):
        ui_module._load_assets()


def test_state(running):
    _fake, _wifi, base = running
    status, body, _type = get(base + "/api/state")
    assert status == 200
    state = json.loads(body)
    assert state["interval"] == 300
    assert state["photo_version"] is not None


def test_state_reports_the_engine_pause_and_the_interval_steps(running):
    """The page must not guess the pause flag, and must offer the real steps."""
    fake, _wifi, base = running
    fake.hold_state = True
    _status, body, _type = get(base + "/api/state")
    state = json.loads(body)
    assert state["paused"] is True
    assert [item["seconds"] for item in state["intervals"]] == [2, 5, 15, 60, 300, 3600]
    assert state["intervals"][-1]["label"] == "1 h"


def test_state_reports_the_deployed_versions(running, tmp_path, monkeypatch):
    """The Wi-Fi tab shows which releases the frame runs, so the owner sees at
    a glance what it is on: the app version from the updater's marker inside
    the release slot, and the fleet-config version from the applied fleet
    checkout's manifest."""
    import webui.phrame_webui.server as server_mod

    marker = tmp_path / "PHRAME_RELEASE"
    marker.write_text("version=v1.7.0\ncommit=d4d8a3e\n", encoding="utf-8")
    manifest = tmp_path / "MANIFEST.json"
    manifest.write_text(json.dumps({"config_version": "v1.7.0"}), encoding="utf-8")
    monkeypatch.setattr(server_mod, "APP_RELEASE_MARKER", str(marker))
    monkeypatch.setattr(server_mod, "FLEET_MANIFEST", str(manifest))

    _fake, _wifi, base = running
    _status, body, _type = get(base + "/api/state")
    state = json.loads(body)
    assert state["app_version"] == "v1.7.0"
    assert state["fleet_version"] == "v1.7.0"


def test_versions_are_absent_off_a_frame(running, tmp_path, monkeypatch):
    """No marker and no fleet checkout (a dev machine) means no version line,
    never an error -- and a garbage manifest is read as none, not a crash."""
    import webui.phrame_webui.server as server_mod

    garbage = tmp_path / "MANIFEST.json"
    garbage.write_text("not json", encoding="utf-8")
    monkeypatch.setattr(server_mod, "APP_RELEASE_MARKER", str(tmp_path / "nope"))
    monkeypatch.setattr(server_mod, "FLEET_MANIFEST", str(garbage))

    _fake, _wifi, base = running
    _status, body, _type = get(base + "/api/state")
    state = json.loads(body)
    assert state["app_version"] is None
    assert state["fleet_version"] is None


def test_a_restarting_engine_does_not_break_the_page(tmp_path):
    """The engine is restarting more often than the page polls it; the page must
    keep working on the last known state instead of failing every poll."""

    class Unreachable(FakeSlideshow):
        def interval(self) -> int:
            raise urllib.error.URLError("connection refused")

    fake = Unreachable()
    fake.interval_seconds = 60
    webui = WebUI(fake, str(tmp_path / "photo.jpg"), wifi=FakeWifi())
    state = webui.state()
    assert state["interval"] == 0  # nothing known yet
    assert state["paused"] is None
    assert state["intervals"]  # the dropdown is still offered


def test_state_reports_an_unknown_pause(running):
    """When the engine publishes no state the UI shows neither icon as truth."""
    fake, _wifi, base = running
    fake.hold_state = None
    _status, body, _type = get(base + "/api/state")
    assert json.loads(body)["paused"] is None


def test_a_wedged_engine_stops_the_polling_storm(tmp_path, monkeypatch):
    """While the engine does not answer the page must not ask on every poll:
    the failing requests pile up inside an engine that already struggles. The
    first failure is logged with a traceback, the rest stay one-liners."""
    import webui.phrame_webui.server as server_mod

    monkeypatch.setattr(server_mod, "ENGINE_RETRY_SECONDS", 30.0)

    attempts = 0

    class Wedged(FakeSlideshow):
        def interval(self) -> int:
            nonlocal attempts
            attempts += 1
            raise urllib.error.URLError("timed out")

    fake = Wedged()
    fake.interval_seconds = 60
    webui = WebUI(fake, str(tmp_path / "photo.jpg"), wifi=FakeWifi())
    for _ in range(5):  # the page polls every few seconds; the engine stays down
        state = webui.state()
    assert attempts == 1  # one failing request, not five
    assert state["interval"] == 0  # the last known state is still reported

    # once the retry window passes the engine is asked again
    webui._engine_down_until = 0.0
    webui.state()
    assert attempts == 2


def test_an_engine_error_response_stops_the_polling_storm(tmp_path, monkeypatch):
    """An engine that answers with an error of its own -- a 500 from one of its
    endpoints, which the REST seam raises as ``RuntimeError`` -- must not turn
    the whole page into an error: the state keeps reporting the last known
    values and the page stops asking until the engine answers again. (On the
    frame one wedged endpoint took every 1 s poll down with it.)"""
    import webui.phrame_webui.server as server_mod

    monkeypatch.setattr(server_mod, "ENGINE_RETRY_SECONDS", 30.0)

    attempts = 0

    class Erroring(FakeSlideshow):
        def interval(self) -> int:
            nonlocal attempts
            attempts += 1
            raise RuntimeError("GET /api/settings -> HTTP 500: Internal Server Error")

    fake = Erroring()
    fake.interval_seconds = 42
    webui = WebUI(fake, str(tmp_path / "photo.jpg"), wifi=FakeWifi())
    for _ in range(5):  # the page polls every second; the engine keeps failing
        state = webui.state()
    assert attempts == 1  # one failing request, not five
    assert state["interval"] == 0  # the last known state is still reported

    # once the retry window passes the engine is asked again
    webui._engine_down_until = 0.0
    webui.state()
    assert attempts == 2


def test_the_outage_logs_a_traceback_once(tmp_path, monkeypatch, caplog):
    """A long engine outage must not fill the journal with identical
    tracebacks: the first failure carries one, later ones are one-liners."""
    import logging

    import webui.phrame_webui.server as server_mod

    monkeypatch.setattr(server_mod, "DOWN_LOG_SECONDS", 0.0)

    class Wedged(FakeSlideshow):
        def interval(self) -> int:
            raise urllib.error.URLError("timed out")

    webui = WebUI(Wedged(), str(tmp_path / "photo.jpg"), wifi=FakeWifi())
    with caplog.at_level(logging.INFO, logger="webui.phrame_webui.server"):
        for _ in range(4):
            webui._engine_down_until = 0.0  # skip the retry window, log every time
            webui.state()
    tracebacks = [r for r in caplog.records if r.exc_info]
    assert len(tracebacks) == 1  # only the first failure carries a traceback
    assert sum("engine unreachable" in r.getMessage() for r in caplog.records) == 4


def test_photo(running):
    _fake, _wifi, base = running
    status, body, content_type = get(base + "/api/photo")
    assert status == 200
    assert content_type == "image/jpeg"
    assert body == b"\xff\xd8\xff\xd9"


def test_missing_photo_is_404(running, tmp_path):
    _fake, _wifi, _base = running
    httpd = make_server(FakeSlideshow(), str(tmp_path / "nope.jpg"), None, "127.0.0.1", 0)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/photo", timeout=5)
        assert exc.value.code == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_action_next(running):
    fake, _wifi, base = running
    status, body = post(base + "/api/action", {"action": "next"})
    assert status == 200
    assert body == {"ok": True}
    assert "next" in fake.calls


def test_action_previous_and_hold(running):
    fake, _wifi, base = running
    post(base + "/api/action", {"action": "previous"})
    post(base + "/api/action", {"action": "hold"})
    assert "previous" in fake.calls
    assert "hold" in fake.calls


def test_unknown_action_is_400(running):
    _fake, _wifi, base = running
    assert post_expect_error(base + "/api/action", {"action": "bogus"}) == 400


def test_interval_selects_a_step(running):
    fake, _wifi, base = running
    status, body = post(base + "/api/interval", {"interval": 60})
    assert status == 200
    assert body["interval"] == 60
    assert body["label"] == "1 min"
    assert "set_interval:60" in fake.calls
    assert fake.interval_seconds == 60


def test_interval_rejects_a_non_step(running):
    """A mistyped or hostile value must not reach the engine."""
    _fake, _wifi, base = running
    assert post_expect_error(base + "/api/interval", {"interval": "soon"}) == 400
    assert post_expect_error(base + "/api/interval", {}) == 400


# -- the Wi-Fi tab ---------------------------------------------------------


def test_wifi_state(running):
    _fake, _wifi, base = running
    status, body, _type = get(base + "/api/wifi")
    assert status == 200
    data = json.loads(body)
    assert data["status"] == {"connected": True, "ssid": "HomeNet", "ip": "192.168.1.42"}
    assert data["networks"][0] == {"ssid": "HomeNet", "signal": 80, "security": "WPA2"}
    # the tab shows the frame's saved connections too, not only the one in use
    assert data["configured"] == [
        {"name": "HomeNet", "active": True},
        {"name": "WorkNet", "active": False},
    ]


def test_wifi_rescan_asks_the_radio(running):
    """The rescan button must reach nmcli, not just redraw the cached list."""
    _fake, wifi, base = running
    get(base + "/api/wifi")
    assert wifi.last_rescan is False
    get(base + "/api/wifi?rescan=1")
    assert wifi.last_rescan is True


def test_wifi_connect(running):
    _fake, wifi, base = running
    status, body = post(base + "/api/wifi/connect", {"ssid": "HomeNet", "password": "pw"})
    assert status == 200
    assert body == {"ok": True}
    assert wifi.connects == [("HomeNet", "pw", "")]


def test_wifi_connect_passes_the_security_on(running):
    """The scanned network's SECURITY field decides the profile's key management,
    so it has to travel from the page to the helper."""
    _fake, wifi, base = running
    status, _body = post(
        base + "/api/wifi/connect",
        {"ssid": "TRADR-CTU", "password": "pw", "security": "WPA2"},
    )
    assert status == 200
    assert wifi.connects == [("TRADR-CTU", "pw", "WPA2")]


def test_wifi_connect_failure_is_400(running):
    _fake, _wifi, base = running
    request = urllib.request.Request(
        base + "/api/wifi/connect",
        data=json.dumps({"ssid": "HomeNet", "password": "wrong"}).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(request, timeout=5)
    assert exc.value.code == 400
    assert "Secrets were not specified" in json.loads(exc.value.read())["error"]


def test_wifi_connect_non_string_is_400(running):
    _fake, _wifi, base = running
    assert post_expect_error(base + "/api/wifi/connect", {"ssid": 5, "password": "x"}) == 400


# -- the panel popups -------------------------------------------------------


def test_an_action_says_itself_on_the_panel():
    """An action taken from the phone says the same thing on the panel as the
    same action taken from a button -- otherwise next/prev are silent there."""
    fake, popup = FakeSlideshow(), RecordingPopup()
    webui = WebUI(fake, "/nonexistent.jpg", None, popup)
    assert webui.action("next")
    assert webui.action("previous")
    assert popup.shown == [("Další", 1.5), ("Předchozí", 1.5)]


def test_the_popup_is_shown_before_the_engine_answers():
    """The engine takes seconds to answer while converting; a popup that
    arrives afterwards reads as a different press."""

    class Slow(FakeSlideshow):
        def next(self) -> None:
            super().next()
            popup.shown.append(("engine answered", 0))

    popup = RecordingPopup()
    WebUI(Slow(), "/nonexistent.jpg", None, popup).action("next")
    assert [text for text, _ in popup.shown] == ["Další", "engine answered"]


def test_holding_says_which_direction_it_goes():
    fake = FakeSlideshow(paused=False)  # playing -> holding
    popup = RecordingPopup()
    WebUI(fake, "/nonexistent.jpg", None, popup).action("hold")
    assert popup.shown[0][0] == "Pauza"


def test_the_interval_is_announced_before_it_is_set():
    fake = FakeSlideshow()
    popup = RecordingPopup()
    webui = WebUI(fake, "/nonexistent.jpg", None, popup)
    webui.set_interval(60)
    assert popup.shown[0] == ("Interval: 1 min", 10)
    assert fake.calls == ["set_interval:60"]


def test_an_unreachable_panel_does_not_fail_the_action():
    fake = FakeSlideshow()
    popup = RecordingPopup(error=OSError("fim is down"))
    assert WebUI(fake, "/nonexistent.jpg", None, popup).action("next")
    assert fake.calls == ["next"]


def test_an_unknown_action_shows_nothing():
    popup = RecordingPopup()
    assert WebUI(FakeSlideshow(), "/nonexistent.jpg", None, popup).action("bogus") is False
    assert popup.shown == []


def test_no_panel_at_all_is_fine():
    """The UI works with the popup unconnected (e.g. --no-popup)."""
    fake = FakeSlideshow()
    assert WebUI(fake, "/nonexistent.jpg", None, None).action("next")
    assert fake.calls == ["next"]


# -- the sources tab -------------------------------------------------------

# The engine's photo table as the event and dedup columns make it (patches
# 0015, 0022); a real database so the tab's SQL is exercised, not mocked away.
INDEX_SCHEMA = """
CREATE TABLE photos (
    source TEXT NOT NULL, id TEXT NOT NULL, created TEXT NOT NULL,
    shown INTEGER NOT NULL DEFAULT 0, event TEXT, signature TEXT,
    PRIMARY KEY (source, id)
);
"""
# (source, id, created, event, signature). Distinct photos, so no two share a
# signature and every row is a kept copy; a NULL signature also stands for "not
# deduplicated yet", which the tab's count rule keeps.
INDEX_ROWS = [
    ("Local", "/photos-orig/Martin/a.jpg", "2021-05-02T10:00:00", "Martin", None),
    ("Local", "/photos-orig/Martin/b.jpg", "2021-05-03T10:00:00", "Martin", None),
    ("Local", "/photos-orig/loose.jpg", "2022-01-01T09:00:00", None, None),
    ("Drive", "1AbCdEf", "2019-07-08T09:00:00", None, None),
]


class _NoEngine:
    """The settings protocol, unimplemented: the route tests never reach it.

    Raising here is the point -- a route that quietly read or wrote the engine's
    configuration instead of going through the injected manager would fail loudly
    rather than pass against a fake.
    """

    def setting(self, name: str) -> str:
        raise AssertionError("the route tests must not read the engine")

    def set_settings(self, values: dict) -> None:
        raise AssertionError("the route tests must not write the engine")


class FakeShares(Shares):
    """The source changes, recorded rather than run.

    What these tests are about is the route -- which fields arrive, and how a
    refusal is answered -- not the root helper behind them; that is
    ``test_webui_shares.py``.
    """

    def __init__(self) -> None:
        super().__init__(_NoEngine())
        self.calls: list[tuple[str, object]] = []
        self.failure: Exception | None = None
        self.answer: dict[str, object] = {"ok": True}
        self.configured: dict[str, object] = {
            "shares": [{"name": "attic", "mount_point": "/mnt/phrame/attic", "mounted": True}],
            "local_folders": [],
            "drive": True,
            "drive_folders": ["1AbCdEf"],
        }

    def overview(self) -> dict[str, object]:
        return dict(self.configured)

    def _record(self, name: str, argument: object) -> dict[str, object]:
        self.calls.append((name, argument))
        if self.failure is not None:
            raise self.failure
        return {"ok": True, "name": "attic", **self.answer}

    def add_share(self, share: Mapping[str, str], password: str = "") -> dict[str, object]:
        return self._record("add_share", (dict(share), password))

    def remove_share(self, mount_point: str) -> dict[str, object]:
        return self._record("remove_share", mount_point)

    def add_drive_folder(self, folder: str) -> dict[str, object]:
        return self._record("add_drive_folder", folder)

    def remove_drive_folder(self, folder: str) -> dict[str, object]:
        return self._record("remove_drive_folder", folder)

    def add_local_folder(self, path: str, name: str = "") -> dict[str, object]:
        return self._record("add_local_folder", (path, name))

    def remove_local_folder(self, path: str) -> dict[str, object]:
        return self._record("remove_local_folder", path)


@dataclass
class IndexedFrame:
    """A running server and the tmpfs files it talks to over."""

    base: str
    directory: Path
    shares: FakeShares
    slideshow: FakeSlideshow

    @property
    def focus(self) -> Path:
        return self.directory / "focus.json"

    @property
    def excluded(self) -> Path:
        return self.directory / "excluded.json"

    @property
    def current_event(self) -> Path:
        return self.directory / "current-event.json"


@pytest.fixture
def indexed(tmp_path, monkeypatch):
    """A running server whose Sources tab reads a real (small) photo index."""
    from webui.phrame_webui.sources import Sources

    db = tmp_path / "photos.db"
    with sqlite3.connect(db) as connection:
        connection.executescript(INDEX_SCHEMA)
        connection.executemany("INSERT INTO photos VALUES (?, ?, ?, 0, ?, ?)", INDEX_ROWS)
    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(tmp_path / "excluded.json"))
    monkeypatch.setenv("PHRAME_CURRENT_EVENT", str(tmp_path / "current-event.json"))
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"\xff\xd8\xff\xd9")
    shares = FakeShares()
    slideshow = FakeSlideshow()
    httpd = make_server(
        slideshow,
        str(photo),
        FakeWifi(),
        "127.0.0.1",
        0,
        sources=Sources(db),
        shares=shares,
    )
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield IndexedFrame(f"http://127.0.0.1:{port}", tmp_path, shares, slideshow)
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_the_state_says_whether_an_event_is_being_played(indexed):
    """The main tab's indicator reads the focus from the state -- the same seam
    as the drawn event, and no engine endpoint (ADR 0020)."""
    _status, body, _type = get(indexed.base + "/api/state")
    assert json.loads(body)["focus"] is None
    indexed.focus.write_text(json.dumps({"event": "Martin"}), encoding="utf-8")
    _status, body, _type = get(indexed.base + "/api/state")
    assert json.loads(body)["focus"] == {"event": "Martin", "label": "Martin"}


def test_an_unnamed_focus_is_labelled_on_the_state(indexed):
    """The photos with no event are a focus like any other; the indicator shows
    the readable label, not the empty string."""
    indexed.focus.write_text(json.dumps({"event": ""}), encoding="utf-8")
    _status, body, _type = get(indexed.base + "/api/state")
    assert json.loads(body)["focus"] == {"event": "", "label": "(bez názvu)"}


def test_the_state_reports_the_position_within_a_focused_event(indexed):
    """While one event plays, the drawn event carries the photo's ordinal and the
    event's photo count, so the main tab shows "3 / 24" beside the event's name."""
    indexed.current_event.write_text(
        json.dumps({"event": "Martin", "photo": "/p/3.jpg", "position": 3, "total": 24}),
        encoding="utf-8",
    )
    _status, body, _type = get(indexed.base + "/api/state")
    assert json.loads(body)["event"] == {
        "event": "Martin",
        "label": "Martin",
        "position": 3,
        "total": 24,
    }


def test_a_library_draw_reports_no_position_on_the_state(indexed):
    """Without a focus the drawn event has no ordinal; the state leaves the
    fields out rather than serving nulls the page would have to guard against."""
    indexed.current_event.write_text(
        json.dumps({"event": "Martin", "photo": "/p/1.jpg"}), encoding="utf-8"
    )
    _status, body, _type = get(indexed.base + "/api/state")
    event = json.loads(body)["event"]
    assert event["event"] == "Martin"
    assert "position" not in event and "total" not in event


def test_hiding_the_drawn_event_switches_to_another_photo_now(indexed):
    """The exclusion is saved, and the photo on screen belongs to the event
    just hidden -- the frame must not keep showing it until the next scheduled
    draw, which on a long interval reads as the hide doing nothing."""
    indexed.current_event.write_text(json.dumps({"event": "Martin"}), encoding="utf-8")
    status, _body = post(indexed.base + "/api/sources/hide", {"event": "Martin"})
    assert status == 200
    assert indexed.slideshow.calls == ["next"]
    assert json.loads(indexed.excluded.read_text())["events"] == ["Martin"]


def test_hiding_another_event_leaves_the_photo_on_screen(indexed):
    indexed.current_event.write_text(json.dumps({"event": "Martin"}), encoding="utf-8")
    post(indexed.base + "/api/sources/hide", {"event": "Jana"})
    assert indexed.slideshow.calls == []


def test_a_frame_that_cannot_answer_still_hides_the_event(indexed):
    """The exclusion is the decision; the immediate switch is a courtesy. An
    engine that is restarting must not turn the hide into a failure -- the next
    draw skips the event whether or not this switch lands."""
    indexed.current_event.write_text(json.dumps({"event": "Martin"}), encoding="utf-8")
    indexed.slideshow.next_error = OSError("engine restarting")
    status, _body = post(indexed.base + "/api/sources/hide", {"event": "Martin"})
    assert status == 200
    assert json.loads(indexed.excluded.read_text())["events"] == ["Martin"]


def test_playing_an_event_starts_it_without_waiting_for_the_interval(indexed):
    """The tap writes the focus; the frame must start drawing that event now,
    not at the next scheduled photo change -- which on a 5-minute interval
    reads as the tap being ignored."""
    status, _body = post(indexed.base + "/api/sources/play", {"event": "Martin"})
    assert status == 200
    assert indexed.slideshow.calls == ["next"]
    assert json.loads(indexed.focus.read_text()) == {"event": "Martin"}


def test_playing_everything_also_switches_at_once(indexed):
    post(indexed.base + "/api/sources/play", {})
    assert indexed.slideshow.calls == ["next"]


def test_the_page_offers_the_sources_tab(indexed):
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    assert "Zdroje" in text  # the tab
    assert "sources-view" in text


def test_the_page_offers_the_hide_and_show_controls(indexed):
    """The Sources tab hides an event per row and lists what is hidden; the page
    must carry the strings and the section for it."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    assert "Skrýt" in text
    assert "Zobrazit" in text
    assert "sources-excluded" in text


def test_the_page_carries_a_loading_spinner(indexed):
    """The frame's reads and writes can take seconds -- the index query behind
    the sources and events tabs, a Wi-Fi scan, a share install -- so every one
    of them wears a spinner: the CSS ring, the list-loading helper and the
    busy-button helper are all on the page, and a failing load must not leave
    the spinner spinning over an error."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    # the ring itself and its animation
    assert ".spinner" in text
    assert "@keyframes phrame-spin" in text
    # the two helpers the page builds on
    assert "function loadingBox(" in text
    assert "function setBusy(" in text
    # the sources lists load behind the spinner on the first load, and a
    # later reload dims the content on screen instead of hiding it
    assert "SOURCES_LIST_IDS" in text
    assert 'box.innerHTML = loadingBox("")' in text
    assert 'box.classList.add("lists-busy")' in text
    assert ".lists-busy { opacity: 0.45; pointer-events: none; }" in text
    assert "the spinner must not spin forever over an error" in text
    # the Wi-Fi scan wears the spinner beside its label
    assert "loadingBox(I18N.scanning)" in text


def test_the_page_jumps_with_keys_and_floating_buttons(indexed):
    """A tab's view scrolls inside itself (the body never does), so the
    browser's own scroll keys -- which scroll the document -- did nothing.
    The page must therefore scroll the active view on the scroll keys (Home
    and End jump to an edge, PageUp/PageDown flip a screen, the arrows nudge
    a few rows), and carry the floating buttons a phone (with no such keys)
    taps instead."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    # the floating cluster and its two buttons, with translated accessible
    # names (the glyphs are inline SVG in currentColor)
    assert 'id="scroll-fab"' in text
    assert 'id="scroll-top"' in text
    assert 'id="scroll-bottom"' in text
    # every scroll key is handled: the edges, a screenful, and a nudge
    assert 'key === "Home" || key === "End"' in text
    assert 'key === "PageUp" || key === "PageDown"' in text
    assert 'key === "ArrowUp" || key === "ArrowDown"' in text
    # and a text field keeps its own cursor behaviour
    assert 'tag === "INPUT"' in text
    # the scrolling acts on the active view, not the document: the edges jump
    # (smoothly), the page and arrow keys step from where the view is
    assert "function activeScrollContainer(" in text
    assert "view.scrollTo({ top:" in text
    assert "view.scrollBy({" in text
    assert "* view.clientHeight" in text
    assert "SCROLL_ARROW_STEP" in text
    # each button shows only in the direction that is available, and the pair
    # only on a tab that scrolls at all
    assert "function updateScrollFab(" in text
    assert "#scroll-fab.shown { display: flex; }" in text
    assert "#scroll-fab button.hidden { display: none; }" in text
    # a list that loads after its tab opened grows the view with no scroll or
    # resize to report it, so the scrollable views are watched for children
    assert "new MutationObserver(updateScrollFab)" in text


def test_the_state_poll_throttles_itself(indexed):
    """An overloaded frame answers /api/state slowly or not at all: the page
    keeps exactly one state request outstanding -- a tick that finds one in
    flight is skipped -- cuts a wedged connection loose after a timeout, and
    stretches the cadence after a failing poll, instead of stacking a request
    per tick onto the frame that already struggles."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    # one request at a time, however slow the frame answers
    assert "if (pollInFlight) return;" in text
    # a wedged connection is cut loose so the guard is never held forever
    assert "new AbortController()" in text
    # failing polls stretch the cadence; the first success brings it back
    assert "pollFails += 1;" in text
    assert "pollFails = 0;" in text
    assert "POLL_MS * 2 ** pollFails" in text
    assert "POLL_MAX_MS" in text
    # the fixed one-second interval is gone: the loop schedules itself
    assert "setInterval(poll, 1000)" not in text


def test_the_page_lets_the_frame_push_its_state(indexed):
    """The frame pushes its state over one long-lived stream (GET /api/stream,
    Server-Sent Events) instead of the page asking on a timer: the page applies
    what arrives as it lands, reads the heartbeat as "the stream is alive",
    and keeps the poll as the fallback that takes over whenever the stream
    stops delivering."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    # the stream and its two event kinds
    assert 'new EventSource("/api/stream")' in text
    assert 'stream.addEventListener("state"' in text
    assert 'stream.addEventListener("ping", alive)' in text
    # a connection error hands over to the fallback poll
    assert "stream.onerror" in text
    # both paths apply the state through the same seam
    assert "function applyState(" in text
    # the fallback loop holds off while the stream is healthy
    assert "streamFresh()" in text


class StateStream:
    """A live ``/api/stream`` connection, read line by line.

    ``urllib`` would wait for the body of a stream that never ends, so the SSE
    frames are read off a raw socket instead.
    """

    def __init__(self, base_url: str, timeout: float = 8.0) -> None:
        parsed = urllib.parse.urlparse(base_url)
        self._socket = socket.create_connection((parsed.hostname, parsed.port), timeout=timeout)
        self._socket.settimeout(timeout)
        self._socket.sendall(b"GET /api/stream HTTP/1.1\r\nHost: localhost\r\n\r\n")
        self._file = self._socket.makefile("rb")
        # skip the response headers
        while True:
            line = self._file.readline()
            if line in (b"\r\n", b"\n", b""):
                break

    def readline(self) -> str:
        line = self._file.readline()
        if not line:
            raise AssertionError("the stream ended")
        return line.decode("utf-8").rstrip("\r\n")

    def states(self, count: int) -> list[dict]:
        """The next ``count`` state events, parsed."""
        states: list[dict] = []
        while len(states) < count:
            line = self.readline()
            if line.startswith("data: "):
                states.append(json.loads(line[len("data: ") :]))
        return states

    def close(self) -> None:
        self._file.close()
        self._socket.close()


def test_the_stream_pushes_a_state_change_without_a_new_request(indexed):
    """The phone opens one stream and gets every change pushed: the first event
    is the state at connect, and a focus written afterwards arrives on the same
    connection -- no polling involved."""
    stream = StateStream(indexed.base)
    try:
        first = stream.states(1)[0]
        assert first["focus"] is None
        assert first["paused"] is False
        indexed.focus.write_text(json.dumps({"event": "Martin"}), encoding="utf-8")
        second = stream.states(1)[0]
        assert second["focus"] == {"event": "Martin", "label": "Martin"}
    finally:
        stream.close()


def test_the_stream_heartbeats_while_nothing_changes(indexed, monkeypatch):
    """An idle frame must not let the connection rot: the stream carries a
    heartbeat -- a comment for intermediaries and a ``ping`` event for the page,
    which reads it as "still alive" and keeps its fallback poll away."""
    from webui.phrame_webui import server as server_module

    monkeypatch.setattr(server_module, "STREAM_HEARTBEAT_SECONDS", 0.0)
    stream = StateStream(indexed.base)
    try:
        stream.states(1)  # the state at connect
        # the next line must be a heartbeat, not silence and not a repeat
        for _ in range(200):
            line = stream.readline()
            if line.startswith(":") or line == "event: ping":
                return
        raise AssertionError("no heartbeat on an idle stream")
    finally:
        stream.close()


def test_the_long_taking_actions_wear_the_spinner(indexed):
    """Every frame-side change that can take seconds -- the hide/show toggles,
    the three removals, the three add forms, play-everything and the main
    tab's focus toggle -- puts the spinner on its own button while the frame
    works, so a tap never reads as ignored."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    assert text.count("setBusy(btn, true)") >= 8
    # the hide/show toggle passes itself to the change it starts
    assert "showEventAgain(event, toggle)" in text
    assert "hideEvent(event, toggle)" in text
    # the trash bin passes itself to the removal it confirms
    assert "onRemove(button)" in text


def test_the_page_offers_playing_the_event_on_screen(indexed):
    """FR-E: the main tab's linked toggle pair -- "Everything" and "Event" --
    with the text row under it; the cross that used to sit beside the label is
    gone, the toggle is the cancel."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    assert "mode-all" in text
    assert "mode-event" in text
    assert "play-mode-toggle" in text
    assert "play-current-event" not in text
    assert "play-mode-cancel" not in text
    # the first/last jump buttons of single-event mode, hidden until one plays
    assert 'id="first"' in text
    assert 'id="last"' in text


def test_the_page_offers_the_events_order_toggle(indexed):
    """The events tab orders its list by name or newest first: the same linked
    pair of toggle buttons the main tab uses (the ``mode-btn`` class), at the
    top of the events view -- above the list they order."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    assert "events-sort-toggle" in text
    assert 'id="sort-name"' in text
    assert 'id="sort-newest"' in text
    assert 'class="mode-btn active"' in text  # by name is the default side
    assert "Jméno" in text and "Nejnovější" in text  # the tokens are filled
    # the pair sits above the events list it orders
    assert text.index('id="sort-name"') < text.index('id="sources-events"')


def test_the_page_folds_the_drive_source_into_the_folder_rows(indexed):
    """The unified row: the page hands the index's Drive entry to the configured
    sources renderer -- which draws the count and date range on the folder card
    (or the section, with several folders) -- instead of listing it twice."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    assert "data.drive_source || null" in text
    assert "function sourceTotals" in text


def test_the_share_card_shows_the_remote_and_its_folded_totals(indexed):
    """The share row leads with the remote share (``//host/...``), not the local
    mount point -- the mount point says nothing about where the photos come from
    -- and carries the count and date range folded in from its indexed row, so
    the share stands for itself in one row."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    assert "share.remote || share.mount_point" in text  # the remote, with a fallback
    assert "function hasTotals" in text  # the folded-totals guard
    # the shared totals renderer serves the drive-folder, share and plain-folder
    # cards alike (the definition plus each call site)
    assert text.count("sourceTotals(") >= 4


def test_the_page_wears_a_type_icon_per_source_and_no_section_captions(indexed):
    """Every source row wears its type icon on the left -- folder for local,
    server for a share, the Drive mark for Drive -- and the section captions
    ("Sources", "Folders and shares", "Google Drive") are gone: the icons say
    what each row is. The folder's owner sits on the same line as its name."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    # the three embedded marks and their consumers
    assert "const SOURCE_ICONS" in text
    assert "sourceIcon(sourceKind(source))" in text  # indexed sources
    assert 'sourceIcon("samba")' in text  # share cards
    assert 'sourceIcon("drive")' in text  # folder cards
    # the captions are gone: no template token, no bundle key, no JS use
    assert "__CONFIGURED_SOURCES__" not in text
    assert '"configured_sources"' not in text
    assert '"google_drive"' not in text
    assert "I18N.google_drive" not in text
    # the owner rides on the name's line, the totals stay on their own
    assert 'createTextNode(" · " + owner)' in text
    assert "Folders and shares" not in text
    assert "Složky a sdílení" not in text


def test_the_add_buttons_wear_their_sources_type_icons(indexed):
    """The three add buttons wear the same type icon as the row each one
    creates -- the server for the share, the folder for the local folder, the
    Drive mark for the Drive folder -- so a tap is told apart by its mark, and
    the button reads like the row it produces."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    assert '["sources-add-share", "samba"]' in text
    assert '["sources-add-local", "local"]' in text
    assert '["sources-add-drive", "drive"]' in text
    # the decoration goes through the same icon helper the rows use, and the
    # buttons lay the icon and the label out in one centred line
    assert "prepend(sourceIcon(kind))" in text
    assert "justify-content: center; gap: 0.45rem" in text


def test_the_tabs_run_photos_events_sources_wifi(indexed):
    """The tab order is the owner's: the library first (photos, then the events
    to narrow it), the plumbing (sources, Wi-Fi) last."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    order = [
        text.index('id="tab-photos"'),
        text.index('id="tab-events"'),
        text.index('id="tab-sources"'),
        text.index('id="tab-wifi"'),
    ]
    assert order == sorted(order)
    # the JS follows the same order, so the click wiring matches the bar
    assert '["photos", "events", "sources", "wifi"]' in text


def test_dates_render_localized_and_date_only(indexed):
    """The page shows dates in the page's language, date only: the index's raw
    ISO date-times (``2005-06-05T17:23:00``) go through a formatter built on the
    ``<html lang>`` locale with ``dateStyle: medium``, and both date displays
    (the source detail line and the Drive totals) use it. The newest-first
    ordering keeps comparing the raw ISO strings -- string compare only works
    on them -- so only the display is localized."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    assert "const DATE_FORMAT" in text
    assert "document.documentElement.lang" in text
    assert 'dateStyle: "medium"' in text
    assert "function formatDate" in text
    # both consumers format; neither shows the raw value
    assert text.count("formatDate(source.oldest)") == 2
    assert '"{oldest}", source.oldest' not in text
    assert '"{newest}", source.newest' not in text


def test_the_sources_list_the_indexed_events(indexed):
    _status, body, _type = get(indexed.base + "/api/sources")
    data = json.loads(body)
    assert {event["name"]: event["count"] for event in data["events"]} == {
        "": 2,
        "Martin": 2,
    }
    # the fixture configures the Drive folder, so the Drive source card is
    # folded into it (``drive_source``) instead of standing as its own row
    assert {source["name"]: source["count"] for source in data["sources"]} == {
        "Local": 3,
    }
    assert data["drive_source"]["count"] == 1
    assert data["total"] == 4
    assert data["focus"] is None
    assert data["excluded"] == []


def test_playing_an_event_writes_the_request(indexed):
    _status, data = post(indexed.base + "/api/sources/play", {"event": "Martin"})
    assert data == {"ok": True, "event": "Martin"}
    assert json.loads(indexed.focus.read_text()) == {"event": "Martin"}
    # and the tab reports it, so the page can mark the running event
    _status, body, _type = get(indexed.base + "/api/sources")
    assert json.loads(body)["focus"]["event"] == "Martin"


def test_playing_everything_clears_it(indexed):
    post(indexed.base + "/api/sources/play", {"event": "Martin"})
    _status, data = post(indexed.base + "/api/sources/play", {})
    assert data["event"] is None
    assert not indexed.focus.exists()


def test_the_photos_without_an_event_can_be_played(indexed):
    """The empty name is a real event -- the photos whose folder gives none --
    and must survive the trip through JSON as ``""``, not as "absent"."""
    _status, data = post(indexed.base + "/api/sources/play", {"event": ""})
    assert data == {"ok": True, "event": ""}
    assert json.loads(indexed.focus.read_text()) == {"event": ""}


def test_a_non_string_event_is_rejected(indexed):
    assert post_expect_error(indexed.base + "/api/sources/play", {"event": 7}) == 400
    assert not indexed.focus.exists()


def test_a_jump_writes_the_request_and_switches_at_once(indexed, tmp_path, monkeypatch):
    """The main tab's First/Last buttons: the same one-shot request the held
    TPhat keys write, plus a photo change so the jump takes hold now."""
    nav = tmp_path / "nav.json"
    monkeypatch.setenv("PHRAME_NAV", str(nav))
    status, data = post(indexed.base + "/api/nav", {"kind": "last"})
    assert status == 200
    assert data == {"ok": True, "kind": "last"}
    assert json.loads(nav.read_text()) == {"kind": "last"}
    assert indexed.slideshow.calls == ["next"]


def test_an_unknown_jump_kind_is_rejected(indexed, tmp_path, monkeypatch):
    nav = tmp_path / "nav.json"
    monkeypatch.setenv("PHRAME_NAV", str(nav))
    assert post_expect_error(indexed.base + "/api/nav", {"kind": "middle"}) == 400
    assert not nav.exists()


# -- hiding an event -------------------------------------------------------
#
# A different lifetime from the focus: the tab writes the exclusion list, the
# ordering plugin reads it on the next photo change, and a reboot keeps it.


def test_hiding_an_event_writes_the_list(indexed):
    _status, data = post(indexed.base + "/api/sources/hide", {"event": "Martin"})
    assert data == {"ok": True, "event": "Martin", "excluded": True}
    assert json.loads(indexed.excluded.read_text()) == {"events": ["Martin"]}
    _status, body, _type = get(indexed.base + "/api/sources")
    assert json.loads(body)["excluded"] == [{"name": "Martin", "label": "Martin"}]


def test_showing_an_event_again_removes_it(indexed):
    post(indexed.base + "/api/sources/hide", {"event": "Martin"})
    _status, data = post(indexed.base + "/api/sources/show", {"event": "Martin"})
    assert data == {"ok": True, "event": "Martin", "excluded": False}
    assert not indexed.excluded.exists()


def test_the_photos_without_an_event_can_be_hidden(indexed):
    """The empty name is a real group; hiding it must not read as "nothing"."""
    _status, data = post(indexed.base + "/api/sources/hide", {"event": ""})
    assert data == {"ok": True, "event": "", "excluded": True}
    _status, body, _type = get(indexed.base + "/api/sources")
    assert json.loads(body)["excluded"] == [{"name": "", "label": "(bez názvu)"}]


@pytest.mark.parametrize("route", ["hide", "show"])
def test_a_non_string_event_is_rejected_by_hide_and_show(indexed, route):
    assert post_expect_error(indexed.base + f"/api/sources/{route}", {"event": 7}) == 400
    assert not indexed.excluded.exists()


def test_a_write_that_fails_reaches_the_phone(indexed, monkeypatch, tmp_path):
    """The exclusion list is the one write to the SD card this feature makes
    (ADR 0018), on a card the project already knows can degrade. A failed write
    must answer the phone -- not drop the connection while the page shows a
    toast for a change that never happened."""
    blocker = tmp_path / "blocker"  # a file where the list's directory belongs
    blocker.write_text("")
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(blocker / "excluded.json"))
    request = urllib.request.Request(
        indexed.base + "/api/sources/hide",
        data=json.dumps({"event": "Martin"}).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as failure:
        urllib.request.urlopen(request, timeout=5)
    assert failure.value.code == 500
    assert "exclusion list" in json.loads(failure.value.read())["error"]
    # and the event is still shown: the tab must not claim otherwise
    _status, body, _type = get(indexed.base + "/api/sources")
    assert json.loads(body)["excluded"] == []


def test_hiding_ends_a_visit_to_the_same_event(indexed):
    """A focus on the event that was just hidden is over -- the tab says so at
    once rather than leaving the frame to drop it later."""
    post(indexed.base + "/api/sources/play", {"event": "Martin"})
    post(indexed.base + "/api/sources/hide", {"event": "Martin"})
    assert not indexed.focus.exists()
    _status, body, _type = get(indexed.base + "/api/sources")
    data = json.loads(body)
    assert data["focus"] is None


def test_the_state_reports_the_event_on_screen(indexed):
    """FR-E: the main tab learns the event of the photo it is showing from
    ``/api/state``, so it needs no new engine endpoint."""
    _status, body, _type = get(indexed.base + "/api/state")
    assert json.loads(body)["event"] is None
    indexed.current_event.write_text(
        json.dumps({"event": "Martin", "photo": "/photos-orig/Martin/a.jpg"}), encoding="utf-8"
    )
    _status, body, _type = get(indexed.base + "/api/state")
    # the photo id stays in the file, where it can be read over ssh; the tab
    # needs the name and the label and nothing else
    assert json.loads(body)["event"] == {"event": "Martin", "label": "Martin"}


def test_the_photos_without_an_event_are_reported_under_their_label(indexed):
    """The main tab shows the label, so the empty name must come back as the
    label rather than as nothing."""
    indexed.current_event.write_text(json.dumps({"event": ""}), encoding="utf-8")
    _status, body, _type = get(indexed.base + "/api/state")
    assert json.loads(body)["event"]["label"] == "(bez názvu)"


def test_a_corrupt_drawn_event_leaves_the_page_working(indexed):
    """The file is written inside a photo change; a half-written one must not
    break the tab or the page."""
    indexed.current_event.write_text('{"event": "Mar', encoding="utf-8")
    _status, body, _type = get(indexed.base + "/api/state")
    assert json.loads(body)["event"] is None


def test_an_unreadable_index_leaves_the_tab_usable(tmp_path, monkeypatch):
    """Right after a reflash the index does not exist yet; the tab must answer
    with an empty library and a note instead of a 500."""
    from webui.phrame_webui.sources import Sources

    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    webui = WebUI(
        FakeSlideshow(), str(tmp_path / "photo.jpg"), None, None, Sources(tmp_path / "no.db")
    )
    data = webui.sources_overview()
    assert data["events"] == []
    assert data["error"]


# -- adding and removing a source -------------------------------------------
#
# FR-C and FR-D: the phone adds a Drive folder or an SMB share and can take it
# back. Installing a share runs a root helper on the frame, so these routes are
# where the owner's intent is checked before anything privileged happens.


def post_expect_failure(url: str, obj: dict) -> tuple[int, dict]:
    """The code *and* the body of a refused change.

    The message is what the owner acts on -- a value ``ShareConfig`` refuses, a
    folder the engine will not take -- so it is part of the contract, not just
    the status line.
    """
    request = urllib.request.Request(
        url,
        data=json.dumps(obj).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as failure:
        urllib.request.urlopen(request, timeout=5)
    return failure.value.code, json.loads(failure.value.read())


SHARE_FORM = {
    "name": "attic",
    "host": "nas.local",
    "share": "photos",
    "user": "peci",
    "mount_point": "/mnt/phrame/attic",
    "password": "s3cret",
}


def test_a_share_can_be_added_from_the_phone(indexed):
    status, data = post(indexed.base + "/api/sources/smb", SHARE_FORM)
    assert status == 200
    assert data["ok"] is True
    name, (share, password) = indexed.shares.calls[0]
    assert name == "add_share"
    # every field of the form arrives, ``domain`` included as the empty string
    # ShareConfig wants, and the mount point is passed through rather than
    # dropped here and chosen by the helper
    assert share == {
        "name": "attic",
        "host": "nas.local",
        "share": "photos",
        "user": "peci",
        "domain": "",
        "mount_point": "/mnt/phrame/attic",
    }
    assert password == "s3cret"


def test_a_share_without_a_mount_point_leaves_the_choice_to_the_helper(indexed):
    """The field is optional; sending it absent must not read as an error, and
    the frame decides where the share lands."""
    form = {key: value for key, value in SHARE_FORM.items() if key != "mount_point"}
    _status, data = post(indexed.base + "/api/sources/smb", form)
    assert data["ok"] is True
    _name, (share, _password) = indexed.shares.calls[0]
    assert share["mount_point"] == ""


def test_a_drive_folder_can_be_added_from_the_phone(indexed):
    """A folder is known by its id *or* by the link the owner pasted; the route
    forwards it as it arrived and lets the engine judge it."""
    link = "https://drive.google.com/drive/folders/1AbCdEf"
    status, data = post(indexed.base + "/api/sources/drive", {"folder": link})
    assert status == 200
    assert data["ok"] is True
    assert indexed.shares.calls == [("add_drive_folder", link)]


def test_a_share_can_be_removed_from_the_phone(indexed):
    status, data = post(indexed.base + "/api/sources/smb/remove", {"mount_point": "/mnt/phrame/x"})
    assert status == 200
    assert data["ok"] is True
    assert indexed.shares.calls == [("remove_share", "/mnt/phrame/x")]


def test_a_drive_folder_can_be_removed_from_the_phone(indexed):
    _status, data = post(indexed.base + "/api/sources/drive/remove", {"folder": "1AbCdEf"})
    assert data["ok"] is True
    assert indexed.shares.calls == [("remove_drive_folder", "1AbCdEf")]


def test_a_local_folder_can_be_added_from_the_phone(indexed):
    """A folder that already lives on the frame needs nothing installed -- the
    route forwards the path and the optional name and lets the engine take it."""
    status, data = post(
        indexed.base + "/api/sources/local", {"path": "/srv/photos", "name": "Fotky"}
    )
    assert status == 200
    assert data["ok"] is True
    assert indexed.shares.calls == [("add_local_folder", ("/srv/photos", "Fotky"))]


def test_a_local_folder_added_without_a_name_gets_the_engines_derivation(indexed):
    """The name is optional: the engine derives a missing one from the folder's
    own name, so the route must send an empty string, not refuse."""
    _status, data = post(indexed.base + "/api/sources/local", {"path": "/srv/photos"})
    assert data["ok"] is True
    assert indexed.shares.calls == [("add_local_folder", ("/srv/photos", ""))]


def test_a_local_folder_can_be_removed_from_the_phone(indexed):
    _status, data = post(indexed.base + "/api/sources/local/remove", {"path": "/srv/photos"})
    assert data["ok"] is True
    assert indexed.shares.calls == [("remove_local_folder", "/srv/photos")]


def test_the_tab_reports_what_is_configured(indexed):
    """FR-C/FR-D need the share to come back as a source, so the tab reads both
    halves -- the indexed events and the configured folders -- from one call."""
    _status, body, _type = get(indexed.base + "/api/sources")
    data = json.loads(body)
    assert data["shares"] == [
        {"name": "attic", "mount_point": "/mnt/phrame/attic", "mounted": True}
    ]
    # each configured folder comes back as a row the tab renders: the raw value
    # (what a removal sends back) plus its cloud link, name and owner. This
    # folder has not been described by a scan, so the extras are empty.
    assert data["drive_folders"] == [
        {"folder": "1AbCdEf", "link": "", "name": "", "owner_name": "", "owner_email": ""}
    ]
    assert data["drive"] is True


def test_the_drive_source_card_is_folded_into_the_folder_rows(indexed):
    """One Drive entry on screen, not two: with folders configured, the index's
    own ``Drive`` card leaves the source list and comes over as ``drive_source``
    -- the count and date range the folder row shows alongside its name and
    owner -- instead of standing as a second row of its own."""
    _status, body, _type = get(indexed.base + "/api/sources")
    data = json.loads(body)
    # the fixture indexes one Drive photo and configures exactly its folder;
    # ``conversion`` is always part of a source row (None when the index has
    # no conversion records to report)
    assert data["drive_source"] == {
        "name": "Drive",
        "count": 1,
        "oldest": "2019-07-08T09:00:00",
        "newest": "2019-07-08T09:00:00",
        "conversion": None,
    }
    assert [source["name"] for source in data["sources"]] == ["Local"]


def test_several_drive_folders_keep_their_totals_on_the_source(indexed):
    """An index that has not attributed the photos to folders yet (no ``root:``
    records -- this one predates the recording) cannot give per-folder numbers:
    the rows stay free of them and the source's totals travel on as
    ``drive_source`` for the section to fall back to -- still out of the source
    list."""
    indexed.shares.configured["drive_folders"] = ["1AbCdEf", "2ZyXWv"]
    _status, body, _type = get(indexed.base + "/api/sources")
    data = json.loads(body)
    assert data["drive_source"] is not None
    assert data["drive_source"]["count"] == 1
    assert [source["name"] for source in data["sources"]] == ["Local"]
    assert len(data["drive_folders"]) == 2


def test_a_scanned_drive_folder_is_linked_and_named(tmp_path, monkeypatch):
    """The point of the metadata: a folder the engine has scanned shows its
    cloud link, its name and its owner, so the Sources tab can lead to it in
    Google Drive and say what it is -- instead of a bare, opaque folder id."""
    from webui.phrame_webui.sources import Sources

    db = tmp_path / "photos.db"
    with sqlite3.connect(db) as connection:
        connection.executescript(INDEX_SCHEMA)
        connection.execute(
            "CREATE TABLE source_state ("
            " source TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,"
            " PRIMARY KEY (source, key))"
        )
        connection.execute(
            "INSERT INTO source_state (source, key, value) VALUES (?, ?, ?)",
            (
                "Drive",
                "meta:1AbCdEf_123456789",
                json.dumps(
                    {
                        "name": "Cesta",
                        "owner_name": "Alena",
                        "owner_email": "alena@example.com",
                        "link": "https://drive.google.com/drive/folders/1AbCdEf_123456789",
                    }
                ),
            ),
        )
    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(tmp_path / "excluded.json"))
    shares = FakeShares()
    shares.configured["drive_folders"] = ["1AbCdEf_123456789"]
    webui = WebUI(FakeSlideshow(), str(tmp_path / "photo.jpg"), None, None, Sources(db), shares)
    assert webui.sources_overview()["drive_folders"] == [
        {
            "folder": "1AbCdEf_123456789",
            "link": "https://drive.google.com/drive/folders/1AbCdEf_123456789",
            "name": "Cesta",
            "owner_name": "Alena",
            "owner_email": "alena@example.com",
        }
    ]


def test_drive_folder_rows_carry_the_per_folder_count(tmp_path, monkeypatch):
    """The engine records which configured folder every photo came from, so each
    folder row carries its own count, date range and conversion progress -- the
    per-folder numbers the Sources tab draws, like a local folder's card, rather
    than the whole Drive source's totals on every folder."""
    from webui.phrame_webui.sources import Sources

    db = tmp_path / "photos.db"
    with sqlite3.connect(db) as connection:
        connection.executescript(INDEX_SCHEMA)
        connection.execute(
            "CREATE TABLE source_state ("
            " source TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,"
            " PRIMARY KEY (source, key))"
        )
        connection.executemany(
            "INSERT INTO photos VALUES ('Drive', ?, ?, 0, NULL, NULL)",
            [
                ("1AbCdEfGhIj_p1", "2019-07-08T09:00:00"),
                ("1AbCdEfGhIj_p2", "2020-07-08T09:00:00"),
                ("2ZyXWvAbCdE_p1", "2021-07-08T09:00:00"),
            ],
        )
        connection.executemany(
            "INSERT INTO source_state (source, key, value) VALUES ('Drive', ?, ?)",
            [
                ("root:1AbCdEfGhIj_p1", "1AbCdEfGhIj"),
                ("root:1AbCdEfGhIj_p2", "1AbCdEfGhIj"),
                ("root:2ZyXWvAbCdE_p1", "2ZyXWvAbCdE"),
            ],
        )
    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(tmp_path / "excluded.json"))
    shares = FakeShares()
    shares.configured["drive_folders"] = ["1AbCdEfGhIj", "2ZyXWvAbCdE"]
    webui = WebUI(FakeSlideshow(), str(tmp_path / "photo.jpg"), None, None, Sources(db), shares)
    rows = {row["folder"]: row for row in webui.sources_overview()["drive_folders"]}
    assert rows["1AbCdEfGhIj"]["count"] == 2
    assert rows["1AbCdEfGhIj"]["oldest"] == "2019-07-08T09:00:00"
    assert rows["1AbCdEfGhIj"]["newest"] == "2020-07-08T09:00:00"
    assert rows["2ZyXWvAbCdE"]["count"] == 1
    assert rows["2ZyXWvAbCdE"]["oldest"] == "2021-07-08T09:00:00"
    # no conversion_status table: the folder has a count but no bar
    assert rows["1AbCdEfGhIj"]["conversion"] is None


def test_a_configured_share_and_folder_are_one_row_each(tmp_path, monkeypatch):
    """A configured share or local folder is indexed under its own name too, so
    the index has a row for it; that row folds into the configured card (the
    count and date range it shows under the name) instead of standing as a
    second row of its own -- one row per source on screen, the same folding the
    Drive source gets. The primary ``Local`` folder is not configured here, so
    it keeps its own row, and the page's type icon still reads its ``kind``."""
    from webui.phrame_webui.sources import Sources

    db = tmp_path / "photos.db"
    with sqlite3.connect(db) as connection:
        connection.executescript(INDEX_SCHEMA)
        connection.executemany(
            "INSERT INTO photos VALUES (?, ?, ?, 0, ?, ?)",
            [
                ("Local", "/photos/a.jpg", "2021-01-01T00:00:00", None, None),
                ("attic", "/nas/b.jpg", "2021-01-02T00:00:00", None, None),
                ("usbphotos", "/usb/c.jpg", "2021-01-03T00:00:00", None, None),
            ],
        )
    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    shares = FakeShares()
    shares.configured["shares"] = [
        {"name": "attic", "mount_point": "/mnt/phrame/attic", "mounted": True}
    ]
    shares.configured["local_folders"] = [{"name": "usbphotos", "path": "/srv/usb", "exists": True}]
    webui = WebUI(FakeSlideshow(), str(tmp_path / "photo.jpg"), None, None, Sources(db), shares)
    overview = webui.sources_overview()
    # the configured share and folder leave the indexed list -- folded into
    # their cards -- so each is one row, not two; only Local is left standing
    assert [source["name"] for source in overview["sources"]] == ["Local"]
    assert overview["sources"][0]["kind"] == "local"
    attic = overview["shares"][0]
    assert attic["count"] == 1  # folded from the indexed "attic" row
    assert attic["oldest"] == "2021-01-02T00:00:00"
    usbphotos = overview["local_folders"][0]
    assert usbphotos["count"] == 1


def test_the_conversion_progress_folds_into_the_configured_row(tmp_path, monkeypatch):
    """The progress travels with the indexed row into the configured card, so
    a share being converted shows its bar on its own row, not on a leftover
    indexed source row (which the fold removes)."""
    from datetime import datetime

    from webui.phrame_webui.sources import TIME_FORMAT, Sources

    db = tmp_path / "photos.db"
    with sqlite3.connect(db) as connection:
        connection.executescript(INDEX_SCHEMA)
        connection.execute(
            "CREATE TABLE conversion_status ("
            " source TEXT NOT NULL, id TEXT NOT NULL, created TEXT NOT NULL,"
            " status TEXT NOT NULL, signature TEXT NOT NULL, updated TEXT NOT NULL,"
            " duration REAL, PRIMARY KEY (source, id, created))"
        )
        connection.executemany(
            "INSERT INTO photos VALUES (?, ?, ?, 0, ?, ?)",
            [
                ("attic", "/nas/a.jpg", "2021-01-01T00:00:00", None, None),
                ("attic", "/nas/b.jpg", "2021-01-02T00:00:00", None, None),
            ],
        )
        # one of the two converted a moment ago: the watcher is mid-share
        connection.execute(
            "INSERT INTO conversion_status VALUES (?, ?, ?, 'converted', 'sig', ?, 1.0)",
            (
                "attic",
                "/nas/a.jpg",
                "2021-01-01T00:00:00",
                datetime.now().strftime(TIME_FORMAT),
            ),
        )
    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    shares = FakeShares()
    shares.configured["shares"] = [
        {"name": "attic", "mount_point": "/mnt/phrame/attic", "mounted": True}
    ]
    webui = WebUI(FakeSlideshow(), str(tmp_path / "photo.jpg"), None, None, Sources(db), shares)
    overview = webui.sources_overview()
    assert overview["sources"] == []  # the indexed row folded into the card
    attic = overview["shares"][0]
    assert attic["conversion"] == {
        "total": 2,
        "converted": 1,
        "failed": 0,
        "running": True,
        "queued": True,
    }


def test_the_page_draws_conversion_bars_and_keeps_them_moving(indexed):
    """The bars on the sources and events tabs: one renderer every row feeds,
    the count label from the translation bundle, and a quiet self-polling
    timer while either tab is open -- the stream does not carry the index
    lists, so without it the bars would never climb."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    # the renderer and its call sites on the four kinds of row
    assert "function conversionBar" in text
    assert "appendConversionBar(info, source.conversion)" in text  # indexed sources
    assert "appendConversionBar(info, share.conversion)" in text  # share cards
    assert "appendConversionBar(info, event.conversion)" in text  # event rows
    assert "appendConversionBar(info, shown && shown.conversion)" in text  # drive cards
    # the label comes from the bundle, and the CSS draws the track
    assert "I18N.converting" in text
    assert ".conv-track" in text
    # the queued state: a group the watcher has not reached yet keeps a dimmed
    # bar ("waiting") instead of none -- the newest-first queue can leave a
    # newly added source waiting a long time (the 2027-01-02 Mamka case)
    assert "I18N.queued" in text
    assert "conv.running || conv.queued" in text
    assert ".conv-track.queued .conv-fill" in text
    # the timer: started by the tab switch, quiet loads only, stopped on leaving
    assert "function conversionTimerStart" in text
    assert "conversionTimerStop();" in text
    assert "loadSources(true)" in text


def test_the_page_gives_every_drive_folder_its_own_numbers(indexed):
    """Each Drive folder card shows its own count and date range -- the index
    attributes every photo to the folder it came from -- like a local folder's;
    the Drive source's totals are only the fallback for an index that has not
    attributed the photos to folders yet."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    # the folder card prefers its own numbers, the source's only as a fallback
    assert "const shown = hasTotals(row) ? row : totals" in text
    # the section knows whether any folder was attributed, to decide on the
    # shared totals line
    assert "driveFolders.some(hasTotals)" in text


@pytest.mark.parametrize(
    ("route", "body"),
    [
        ("/api/sources/smb", {"name": 7}),  # a share field of the wrong type
        ("/api/sources/smb", {"password": 7}),
        ("/api/sources/drive", {"folder": 7}),
        ("/api/sources/local", {"path": 7}),
        ("/api/sources/local", {"name": 7}),
        ("/api/sources/smb/remove", {"mount_point": 7}),
        ("/api/sources/local/remove", {"path": 7}),
        ("/api/sources/drive/remove", {"folder": 7}),
    ],
)
def test_a_field_of_the_wrong_type_is_refused(indexed, route, body):
    """``7`` must not become ``"7"``: a number in a mount point or a folder id
    would be installed, not refused."""
    code, data = post_expect_failure(indexed.base + route, body)
    assert code == 400
    assert data["error"]


def test_a_refusal_of_the_frame_comes_back_as_400(indexed):
    """A value ``ShareConfig`` refuses is the owner's to fix, so it arrives as
    the frame's own message rather than as a dropped connection."""
    indexed.shares.failure = ShareError("The user or the group is not a number!")
    code, data = post_expect_failure(indexed.base + "/api/sources/smb", SHARE_FORM)
    assert code == 400
    assert "not a number" in data["error"]


def test_a_failure_of_the_frame_comes_back_as_500(indexed):
    """Something the frame itself could not do is not the owner's fault, and the
    page shows a toast for it instead of hanging."""
    indexed.shares.failure = OSError("the card is full")
    code, data = post_expect_failure(indexed.base + "/api/sources/drive", {"folder": "1AbCdEf"})
    assert code == 500
    assert "adding the folder failed" in data["error"]


@pytest.mark.parametrize(
    "route",
    [
        "/api/sources/smb",
        "/api/sources/smb/remove",
        "/api/sources/local",
        "/api/sources/local/remove",
        "/api/sources/drive",
    ],
)
def test_a_ui_without_an_engine_cannot_change_the_sources(running, route):
    """The UI works with the engine unreachable -- it still serves photos -- but
    a change needs the engine's configuration, so the phone is told plainly."""
    _fake, _wifi, base = running
    code, data = post_expect_failure(
        base + route, {"name": "attic", "host": "nas.local", "folder": "1AbCdEf"}
    )
    assert code == 503
    assert data["error"]


def test_the_page_offers_the_three_forms(indexed):
    """The forms must be in the page: a route the page cannot reach is a feature
    nobody can use from a phone."""
    _status, body, _type = get(indexed.base + "/")
    text = body.decode("utf-8")
    assert "share-form" in text
    assert "local-form" in text
    assert "drive-form" in text
    assert "Přidat sdílení" in text  # the Czech label of the share button
    assert "Přidat složku" in text  # the Czech label of the folder button
    assert "/api/sources/smb" in text
    assert "/api/sources/local" in text
    assert "/api/sources/local/remove" in text
    assert "/api/sources/drive/remove" in text
