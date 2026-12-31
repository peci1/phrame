"""The input daemon's engine REST executor (``input/phrame_input/rest.py``).

The executor turns input actions into localhost REST calls; a fake opener
records the requests and replays canned responses, so the mapping is verified
without a frame.
"""

from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.request
from collections.abc import Sequence
from email.message import Message
from types import SimpleNamespace

import pytest

from input.phrame_input.actions import Action
from input.phrame_input.rest import RestExecutor, next_delay_step
from plugins.phrame_common.focus import EventFocus, read_focus, write_focus

BASE = "http://127.0.0.1:8080"


class FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        """Never suppress exceptions."""


class RecordingOpener:
    """Pops queued responses (bytes, or an exception to raise) and records requests."""

    def __init__(self, responses: list[bytes | BaseException]) -> None:
        self._responses = list(responses)
        self.requests: list[urllib.request.Request] = []

    def __call__(
        self, request: urllib.request.Request, timeout: float | None = None
    ) -> FakeResponse:
        self.requests.append(request)
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return FakeResponse(response)


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(BASE, code, "err", Message(), io.BytesIO(b"{}"))


def settings_json(slide_interval: int) -> bytes:
    return json.dumps(
        {
            "sections": [
                {
                    "name": "Photo",
                    "settings": [{"name": "slide_interval", "value": str(slide_interval)}],
                }
            ]
        }
    ).encode()


class TestNextDelayStep:
    @pytest.mark.parametrize(
        ("current", "expected"),
        [
            (2, 5),
            (5, 15),
            (15, 60),
            (60, 300),
            (300, 3600),
            (3600, 2),  # wraps to the smallest step
            (1, 2),  # below the smallest jumps up to it
            (100, 300),  # an off-step value jumps to the next step above
        ],
    )
    def test_steps(self, current: int, expected: int) -> None:
        assert next_delay_step(current) == expected

    def test_custom_steps(self) -> None:
        assert next_delay_step(5, (5, 10, 20)) == 10
        assert next_delay_step(20, (5, 10, 20)) == 5  # wraps


class TestRestExecutor:
    def build(self, responses: list[bytes | BaseException]) -> tuple[RestExecutor, RecordingOpener]:
        opener = RecordingOpener(responses)
        return RestExecutor(base_url=BASE, opener=opener), opener

    def test_next(self) -> None:
        executor, opener = self.build([b"{}"])
        executor.execute(Action.NEXT)
        assert opener.requests[0].full_url == f"{BASE}/api/action=next"
        assert opener.requests[0].get_method() == "GET"

    def test_previous(self) -> None:
        executor, opener = self.build([b"{}"])
        executor.execute(Action.PREV)
        assert opener.requests[0].full_url == f"{BASE}/api/action=previous"

    def test_play_pause_toggles_hold(self) -> None:
        executor, opener = self.build([b"{}"])
        executor.execute(Action.PLAY_PAUSE)
        assert opener.requests[0].full_url == f"{BASE}/api/action=hold?argument=toggle"

    def test_delay_reads_then_patches_the_interval(self) -> None:
        executor, opener = self.build([settings_json(600), b"{}"])
        executor.execute(Action.DELAY)
        # first reads the current interval ...
        assert opener.requests[0].full_url == f"{BASE}/api/settings"
        assert opener.requests[0].get_method() == "GET"
        # ... then writes the next step
        patch = opener.requests[1]
        assert patch.full_url == f"{BASE}/api/settings"
        assert patch.get_method() == "PATCH"
        assert isinstance(patch.data, bytes)
        assert json.loads(patch.data) == {"slide_interval": 3600}  # 600 -> next step

    def test_qr_shows_the_web_ui_address(self) -> None:
        # connected: the QR key shows a QR of the simplified web UI and makes no
        # engine request
        shown: list[str] = []
        executor = RestExecutor(
            base_url=BASE,
            opener=RecordingOpener([]),
            connected=lambda: True,
            address=lambda: "192.168.1.42",
            show_qr=lambda: shown.append("shown"),
        )
        executor.execute(Action.QR)
        assert shown == ["shown"]
        assert executor.web_ui_url() == "http://192.168.1.42:8081"

    def test_qr_while_offline_raises_the_access_point(self) -> None:
        # no network: there is no address to encode and no phone that could
        # reach one, so the same press re-provisions instead
        seen: list[list[str]] = []
        shown: list[str] = []
        executor = RestExecutor(
            base_url=BASE,
            opener=RecordingOpener([]),
            run_command=lambda argv: seen.append(list(argv)),
            connected=lambda: False,
            show_qr=lambda: shown.append("shown"),
        )
        executor.execute(Action.QR)
        # the session runs in the background; join it so the assertion is not a
        # race with the thread
        assert executor._ap_thread is not None
        executor._ap_thread.join(5)
        assert seen == [["sudo", "-n", "/usr/local/bin/phrame-ap"]]
        assert shown == []

    def test_qr_without_an_address_does_nothing(self) -> None:
        shown: list[str] = []
        executor = RestExecutor(
            base_url=BASE,
            opener=RecordingOpener([]),
            connected=lambda: True,
            address=lambda: None,
            show_qr=lambda: shown.append("shown"),
        )
        executor.execute(Action.QR)
        assert shown == []

    def test_wifi_key_runs_phrame_ap(self) -> None:
        # The Wifi key is a privileged host action, not an engine REST call.
        opener = RecordingOpener([])
        seen: list[list[str]] = []
        executor = RestExecutor(
            base_url=BASE, opener=opener, run_command=lambda argv: seen.append(list(argv))
        )
        executor.execute(Action.WIFI_AP)
        # the session runs in the background; join it so the assertion is not a
        # race with the thread
        assert executor._ap_thread is not None
        executor._ap_thread.join(5)
        assert seen == [["sudo", "-n", "/usr/local/bin/phrame-ap"]]
        assert opener.requests == []

    def test_wifi_key_does_not_block_the_input_loop(self) -> None:
        # The session lasts minutes; the press must return at once or every key
        # pressed during it piles up in the queue and replays on return (the
        # 2026-12-31 finding). A session that has not finished yet keeps
        # ap_active set, which is what tells the daemon to drop the other keys.
        started = threading.Event()
        release = threading.Event()

        def blocking_run(argv: Sequence[str]) -> SimpleNamespace:
            started.set()
            release.wait(5)
            return SimpleNamespace(returncode=0)

        executor = RestExecutor(base_url=BASE, opener=RecordingOpener([]), run_command=blocking_run)
        executor.execute(Action.WIFI_AP)  # must return before the session ends
        assert started.wait(5)
        assert executor.ap_active
        release.set()
        thread = executor._ap_thread
        assert thread is not None
        thread.join(5)
        assert not executor.ap_active

    def test_wifi_key_again_cancels_the_access_point(self) -> None:
        # The same long press while the AP is up is the way out: it runs the
        # cancel helper (synchronously) instead of starting a second session.
        seen: list[list[str]] = []

        def cancel_run(argv: Sequence[str]) -> SimpleNamespace:
            seen.append(list(argv))
            return SimpleNamespace(returncode=0)

        executor = RestExecutor(
            base_url=BASE,
            opener=RecordingOpener([]),
            run_command=cancel_run,
        )
        executor._ap_active = True  # a session is running
        executor.execute(Action.WIFI_AP)
        assert seen == [["sudo", "-n", "/usr/local/bin/phrame-ap-cancel"]]
        assert executor._ap_thread is None  # no session was started

    def test_wifi_key_failure_is_logged_not_raised(self) -> None:
        # A background session must not raise into the input loop (it would
        # only kill the thread): a failed phrame-ap is logged and the flag
        # clears, so the next press works.
        executor = RestExecutor(
            base_url=BASE,
            opener=RecordingOpener([]),
            run_command=lambda argv: SimpleNamespace(returncode=1),
        )
        executor.execute(Action.WIFI_AP)
        assert executor._ap_thread is not None
        executor._ap_thread.join(5)
        assert not executor.ap_active

    def test_busy_frame_is_skipped_not_raised(self) -> None:
        executor, opener = self.build([http_error(409)])
        executor.execute(Action.NEXT)  # 409: logged and skipped, no exception
        assert len(opener.requests) == 1

    def test_other_http_error_raises(self) -> None:
        executor, _ = self.build([http_error(500)])
        with pytest.raises(RuntimeError):
            executor.execute(Action.NEXT)


class TestEventFocus:
    """The event key (C): play the event of the photo on screen, or clear it.

    The focus is the tmpfs file the ordering plugin reads -- the same seam the
    web UI's "play this event" writes -- so the tests point it at a temporary
    file and check the file, plus the redraw that makes the focus take hold at
    once instead of at the next scheduled draw.
    """

    def build(self, responses: list[bytes | BaseException]) -> tuple[RestExecutor, RecordingOpener]:
        opener = RecordingOpener(responses)
        return RestExecutor(base_url=BASE, opener=opener), opener

    def test_focuses_the_drawn_event(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
        monkeypatch.setenv("PHRAME_CURRENT_EVENT", str(tmp_path / "current.json"))
        (tmp_path / "current.json").write_text(json.dumps({"event": "Martin", "photo": "p"}))
        executor, opener = self.build([b"{}"])
        executor.execute(Action.FOCUS_EVENT)
        # the focus is set to the event on screen ...
        assert read_focus() == EventFocus("Martin")
        # ... and a redraw is requested so it takes hold now
        assert opener.requests[0].full_url == f"{BASE}/api/action=next"

    def test_clears_an_existing_focus(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
        monkeypatch.setenv("PHRAME_CURRENT_EVENT", str(tmp_path / "current.json"))
        write_focus("Martin")
        executor, opener = self.build([b"{}"])
        executor.execute(Action.FOCUS_EVENT)
        # the focus is gone ...
        assert read_focus() is None
        # ... and a redraw is requested
        assert opener.requests[0].full_url == f"{BASE}/api/action=next"

    def test_no_drawn_event_does_nothing(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
        monkeypatch.setenv("PHRAME_CURRENT_EVENT", str(tmp_path / "current.json"))
        executor, opener = self.build([])
        executor.execute(Action.FOCUS_EVENT)
        # nothing has been drawn yet: no focus is written and no request made
        assert read_focus() is None
        assert opener.requests == []


class TestJumpToEndOfEvent:
    """Held Back/Enter inside a focused event: jump to its first/last photo.

    The jump is the tmpfs request the web UI's First/Last buttons write -- the
    same seam -- followed by a photo change so it takes hold at once.
    """

    def build(self, responses: list[bytes | BaseException]) -> tuple[RestExecutor, RecordingOpener]:
        opener = RecordingOpener(responses)
        return RestExecutor(base_url=BASE, opener=opener), opener

    def test_first_jump_writes_the_request_and_draws(self, tmp_path, monkeypatch) -> None:
        from plugins.phrame_common.nav import read_nav

        monkeypatch.setenv("PHRAME_NAV", str(tmp_path / "nav.json"))
        executor, opener = self.build([b"{}"])
        executor.execute(Action.FIRST)
        # the request is on file ...
        nav = read_nav()
        assert nav is not None and nav.kind == "first"
        # ... and a photo change is requested so it takes hold now
        assert opener.requests[0].full_url == f"{BASE}/api/action=next"

    def test_last_jump_writes_the_request_and_draws(self, tmp_path, monkeypatch) -> None:
        from plugins.phrame_common.nav import read_nav

        monkeypatch.setenv("PHRAME_NAV", str(tmp_path / "nav.json"))
        executor, opener = self.build([b"{}"])
        executor.execute(Action.LAST)
        nav = read_nav()
        assert nav is not None and nav.kind == "last"
        assert opener.requests[0].full_url == f"{BASE}/api/action=next"

    def test_an_unreachable_frame_drops_the_request(self, tmp_path, monkeypatch) -> None:
        # a request left on file would hijack the next scheduled draw; the
        # frame is unreachable, so it is dropped and the error logged
        from plugins.phrame_common.nav import read_nav

        monkeypatch.setenv("PHRAME_NAV", str(tmp_path / "nav.json"))
        executor, _opener = self.build([http_error(500)])
        executor.execute(Action.FIRST)  # must not raise into the input loop
        assert read_nav() is None
