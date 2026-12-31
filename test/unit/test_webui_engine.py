"""The web UI's engine client: the exact REST calls it makes and its 409
handling, verified with a fake opener (no frame needed)."""

from __future__ import annotations

import io
import json
import time
import urllib.error
from typing import Literal

import pytest

from webui.phrame_webui.engine import DELAY_STEPS, EngineClient, next_delay_step

SETTINGS_300 = json.dumps(
    {"sections": [{"settings": [{"name": "slide_interval", "value": "300"}]}]}
).encode()

SETTINGS_60 = json.dumps(
    {"sections": [{"settings": [{"name": "slide_interval", "value": "60"}]}]}
).encode()


class FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> Literal[False]:
        return False


class FakeOpener:
    """Returns the queued responses in order; raises a queued exception."""

    def __init__(self, *responses: object) -> None:
        self.requests: list[object] = []
        self._responses = list(responses)

    def __call__(self, request: object, timeout: float | None = None) -> FakeResponse:
        self.requests.append(request)
        response = self._responses.pop(0) if self._responses else b"{}"
        if isinstance(response, BaseException):
            raise response
        return FakeResponse(response if isinstance(response, bytes) else b"{}")


def test_next_sends_the_command():
    opener = FakeOpener(b"")
    EngineClient("http://x", opener=opener).next()
    request = opener.requests[0]
    assert request.full_url == "http://x/api/action=next"
    assert request.get_method() == "GET"


def test_previous_sends_the_command():
    opener = FakeOpener(b"")
    EngineClient("http://x", opener=opener).previous()
    assert opener.requests[0].full_url == "http://x/api/action=previous"


def test_toggle_hold_passes_the_argument():
    opener = FakeOpener(b"")
    EngineClient("http://x", opener=opener).toggle_hold()
    assert opener.requests[0].full_url == "http://x/api/action=hold?argument=toggle"


def test_interval_reads_the_setting():
    opener = FakeOpener(SETTINGS_300)
    assert EngineClient("http://x", opener=opener).interval() == 300


def test_the_interval_is_cached_between_polls():
    # /api/settings makes the engine re-read its whole config file, so the
    # page's poll must not fetch it every time; the value only changes through
    # the physical delay button or this UI
    opener = FakeOpener(SETTINGS_300, SETTINGS_300, SETTINGS_300)
    client = EngineClient("http://x", opener=opener)
    assert client.interval() == 300
    assert client.interval() == 300
    assert client.interval() == 300
    assert len(opener.requests) == 1


def test_the_cache_expires(monkeypatch):
    import webui.phrame_webui.engine as engine_mod

    monkeypatch.setattr(engine_mod, "INTERVAL_CACHE_SECONDS", 0.05)
    opener = FakeOpener(SETTINGS_300, SETTINGS_300)
    client = EngineClient("http://x", opener=opener)
    assert client.interval() == 300
    time.sleep(0.06)
    assert client.interval() == 300
    assert len(opener.requests) == 2


def test_set_interval_invalidates_the_cache():
    # interval() reads (1), set_interval() re-reads fresh (2) and patches (3),
    # the next interval() reads the new value (4) -- not the stale cache
    opener = FakeOpener(SETTINGS_300, SETTINGS_300, b"", SETTINGS_60)
    client = EngineClient("http://x", opener=opener)
    assert client.interval() == 300  # cached from here on
    assert client.set_interval(60) == 60
    assert client.interval() == 60  # read fresh after the patch
    assert len(opener.requests) == 4


def test_set_interval_patches_the_engine():
    opener = FakeOpener(SETTINGS_300, b"")
    client = EngineClient("http://x", opener=opener)
    assert client.set_interval(60) == 60
    patch = opener.requests[1]
    assert patch.get_method() == "PATCH"
    assert json.loads(patch.data) == {"slide_interval": 60}


# -- the settings seam: what the Sources tab writes through -----------------
#
# Adding a source is a configuration change, so it goes through the same REST
# endpoint the slide interval uses. Two rules make it safe to build on: a read
# that did not arrive must not look like an empty configuration, and a change
# the engine refused must not look like one it took.

SETTINGS_WITH_FOLDERS = json.dumps(
    {
        "sections": [
            {"settings": [{"name": "slide_interval", "value": "300"}]},
            {
                "settings": [
                    {"name": "extra_local_paths", "value": "/mnt/nas=family,/mnt/attic"},
                    {"name": "drive_folders", "value": "1AbCdEf"},
                ]
            },
        ]
    }
).encode()

CHANGED = json.dumps({"changed": ["extra_local_paths"], "restart": [], "warnings": {}}).encode()


def test_a_setting_is_found_by_walking_the_sections():
    # /api/settings has no flat lookup: the whole configuration comes back
    # grouped into sections, in the order of the WebUI
    opener = FakeOpener(SETTINGS_WITH_FOLDERS)
    assert EngineClient("http://x", opener=opener).setting("drive_folders") == "1AbCdEf"


def test_a_list_entry_arrives_as_the_text_the_file_holds():
    """A STRING_LIST is the raw comma-separated string -- so a caller that wants
    to append one entry has to split and rejoin it itself."""
    opener = FakeOpener(SETTINGS_WITH_FOLDERS)
    value = EngineClient("http://x", opener=opener).setting("extra_local_paths")
    assert value == "/mnt/nas=family,/mnt/attic"


def test_a_setting_that_is_not_configured_is_empty():
    opener = FakeOpener(SETTINGS_WITH_FOLDERS)
    assert EngineClient("http://x", opener=opener).setting("never_heard_of_it") == ""


@pytest.mark.parametrize("answer", [b"{}", b""])
def test_a_document_without_sections_is_an_error(answer):
    """A document without sections is not an empty configuration: reading it as
    one would have a caller append to a list it never saw and write the rest of
    it away."""
    opener = FakeOpener(answer)
    with pytest.raises(RuntimeError):
        EngineClient("http://x", opener=opener).setting("extra_local_paths")


def test_a_refused_read_is_not_an_empty_configuration():
    # 409 = the engine's own WebUI holds unsaved changes; the settings are not
    # readable right now, which is not the same as being empty
    opener = FakeOpener(urllib.error.HTTPError("http://x", 409, "busy", {}, None))
    with pytest.raises(RuntimeError):
        EngineClient("http://x", opener=opener).setting("extra_local_paths")


def test_set_settings_sends_every_value_in_one_change():
    """One PATCH: the engine sets all the values and checks them afterwards, so a
    folder list and the switch that uses it arrive together."""
    opener = FakeOpener(CHANGED)
    client = EngineClient("http://x", opener=opener)
    client.set_settings({"drive_folders": "1AbC", "use_drive": 1})
    patch = opener.requests[0]
    assert patch.get_method() == "PATCH"
    assert json.loads(patch.data) == {"drive_folders": "1AbC", "use_drive": 1}


def test_set_settings_raises_when_the_engine_refused_it():
    """Unlike a photo command, where 409 is a normal not-now, a refused settings
    change is a failure the caller has to hear about; the interval patch of
    yesterday ignores the answer and would swallow it."""
    opener = FakeOpener(urllib.error.HTTPError("http://x", 409, "unsaved", {}, None))
    with pytest.raises(RuntimeError):
        EngineClient("http://x", opener=opener).set_settings({"drive_folders": ""})


def test_an_empty_answer_from_the_engine_is_not_acceptance():
    """The engine always answers a settings change with a JSON body; an empty one
    means the answer never arrived."""
    opener = FakeOpener(b"")
    with pytest.raises(RuntimeError):
        EngineClient("http://x", opener=opener).set_settings({"drive_folders": ""})


def test_paused_reads_the_engine_status_file(tmp_path):
    status = tmp_path / "status.json"
    status.write_text('{"next_update": null, "busy": false, "held": true}')
    assert EngineClient("http://x", status_file=status).paused() is True
    status.write_text('{"held": false}')
    assert EngineClient("http://x", status_file=status).paused() is False


def test_paused_is_none_when_the_engine_publishes_nothing(tmp_path):
    # no status file, and a truncated write mid-flight: unknown, never a guess
    assert EngineClient("http://x", status_file=tmp_path / "absent").paused() is None
    truncated = tmp_path / "status.json"
    truncated.write_text('{"next_update": nu')
    assert EngineClient("http://x", status_file=truncated).paused() is None


def test_a_busy_frame_is_not_an_error():
    # 409 = "changing the photo right now": logged and skipped, never raised
    opener = FakeOpener(urllib.error.HTTPError("http://x", 409, "busy", {}, None))
    EngineClient("http://x", opener=opener).next()  # must not raise


def test_a_real_error_raises():
    error = urllib.error.HTTPError("http://x", 500, "oops", {}, io.BytesIO(b"detail"))
    opener = FakeOpener(error)
    with pytest.raises(RuntimeError):
        EngineClient("http://x", opener=opener).next()


class TestNextDelayStep:
    def test_steps_up(self):
        assert next_delay_step(2) == 5
        assert next_delay_step(300) == 3600

    def test_wraps(self):
        assert next_delay_step(3600) == DELAY_STEPS[0]

    def test_off_step_jumps_to_the_next(self):
        assert next_delay_step(7) == 15
