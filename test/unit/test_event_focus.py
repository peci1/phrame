"""The focus request: "show only this event" (the phone's Sources tab).

The web UI writes it and the ordering plugin reads it; they are separate
processes, so the file between them is the whole contract and is tested from
both ends.
"""

from __future__ import annotations

import json

import pytest

from plugins.phrame_common.focus import (
    UNNAMED_LABEL,
    CurrentEvent,
    EventFocus,
    clear_focus,
    current_event_file,
    focus_file,
    read_current_event,
    read_focus,
    write_current_event,
    write_focus,
)


@pytest.fixture
def focus_path(tmp_path, monkeypatch):
    """A focus file in the test's own directory, never the frame's ``/run``."""
    path = tmp_path / "event-focus.json"
    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(path))
    return path


def test_absent_means_the_whole_library(focus_path) -> None:
    assert focus_path == focus_file()
    assert read_focus() is None


def test_round_trip(focus_path) -> None:
    write_focus("Martin - Švýcarsko")
    assert read_focus() == EventFocus("Martin - Švýcarsko")


def test_the_photos_without_an_event_are_a_focus_too(focus_path) -> None:
    """The empty name is the group of photos whose folder gives no event -- a
    real choice (most of a Drive library), not "no focus"."""
    write_focus("")
    focus = read_focus()
    assert focus == EventFocus("")
    assert focus is not None and focus.label == UNNAMED_LABEL


def test_clearing(focus_path) -> None:
    write_focus("Martin")
    clear_focus()
    assert not focus_path.exists()
    assert read_focus() is None


def test_clearing_when_absent_is_not_an_error(focus_path) -> None:
    clear_focus()


def test_a_half_written_file_is_ignored(focus_path) -> None:
    """A restart can leave a truncated file; the slideshow must not fail on it
    and must fall back to the whole library."""
    focus_path.write_text('{"event": "Mar')
    assert read_focus() is None


def test_a_file_that_is_not_a_focus_is_ignored(focus_path) -> None:
    focus_path.write_text(json.dumps(["Martin"]))
    assert read_focus() is None
    focus_path.write_text(json.dumps({"event": 7}))
    assert read_focus() is None


def test_writing_replaces_the_previous_focus(focus_path) -> None:
    write_focus("one")
    write_focus("two")
    assert read_focus() == EventFocus("two")


def test_no_temporary_file_is_left_behind(focus_path) -> None:
    write_focus("Martin")
    assert [path.name for path in focus_path.parent.iterdir()] == [focus_path.name]


def test_the_label_of_a_named_event_is_its_name() -> None:
    assert EventFocus("Martin").label == "Martin"


# ------------------------------------------------- the event of the drawn photo
#
# The same seam the other way round: the ordering plugin reports the event of
# the photo it drew, which is what lets the main tab offer "play this event"
# without an engine endpoint (ADR 0020 keeps the patch series small).


@pytest.fixture
def drawn_path(tmp_path, monkeypatch):
    """A drawn-event file in the test's own directory, never the frame's /run."""
    path = tmp_path / "current-event.json"
    monkeypatch.setenv("PHRAME_CURRENT_EVENT", str(path))
    return path


def test_no_drawn_event_before_the_first_photo(drawn_path) -> None:
    assert drawn_path == current_event_file()
    assert read_current_event() is None


def test_the_drawn_event_round_trips(drawn_path) -> None:
    write_current_event("Martin - Švýcarsko", "/photos/martin/0001.jpg")
    assert read_current_event() == CurrentEvent("Martin - Švýcarsko", "/photos/martin/0001.jpg")


def test_the_drawn_event_carries_its_position_in_the_focused_event(drawn_path) -> None:
    """While one event plays the plugin also reports where the drawn photo stands
    in it, so the main tab shows the ordinal ("3 / 24") beside the event's name."""
    write_current_event("Martin", "/photos/martin/0003.jpg", position=3, total=24)
    assert read_current_event() == CurrentEvent("Martin", "/photos/martin/0003.jpg", 3, 24)


def test_a_library_draw_reports_no_position(drawn_path) -> None:
    """Without a focus there is no ordinal; the fields are left out of the file
    rather than stored as a meaningless null."""
    write_current_event("Martin", "/photos/martin/0001.jpg")
    drawn = read_current_event()
    assert drawn is not None and drawn.position is None and drawn.total is None
    assert "position" not in drawn_path.read_text(encoding="utf-8")


def test_a_nonsensical_position_is_ignored(drawn_path) -> None:
    """A hand-edited or corrupt file must not hand the page a nonsense ordinal."""
    drawn_path.write_text('{"event": "Martin", "position": 0, "total": -2}', encoding="utf-8")
    drawn = read_current_event()
    assert drawn is not None and drawn.position is None and drawn.total is None


def test_the_drawn_event_without_a_photo(drawn_path) -> None:
    """The photo id is a convenience for reading the file over ssh; the tab only
    needs the event."""
    write_current_event("Martin")
    assert read_current_event() == CurrentEvent("Martin", None)


def test_the_photos_without_an_event_are_reported_under_their_label(drawn_path) -> None:
    write_current_event("")
    drawn = read_current_event()
    assert drawn == CurrentEvent("", None)
    assert drawn is not None and drawn.label == UNNAMED_LABEL


def test_a_half_written_drawn_event_is_ignored(drawn_path) -> None:
    drawn_path.write_text('{"event": "Mar', encoding="utf-8")
    assert read_current_event() is None


def test_a_drawn_event_that_is_not_one_is_ignored(drawn_path) -> None:
    drawn_path.write_text('["Martin"]', encoding="utf-8")
    assert read_current_event() is None
    drawn_path.write_text('{"event": 7}', encoding="utf-8")
    assert read_current_event() is None


def test_each_draw_replaces_the_previous_one(drawn_path) -> None:
    write_current_event("one")
    write_current_event("two")
    assert read_current_event() == CurrentEvent("two", None)


def test_a_drawn_event_that_cannot_be_written_does_not_break_the_draw(
    drawn_path, monkeypatch
) -> None:
    """Reporting happens inside a photo change: a failure is logged and dropped,
    because the frame must go on drawing its photo."""
    blocker = drawn_path.parent / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PHRAME_CURRENT_EVENT", str(blocker / "current-event.json"))
    write_current_event("Martin")  # must not raise


def test_no_temporary_file_is_left_behind_for_the_drawn_event(drawn_path) -> None:
    write_current_event("Martin", "/photos/0001.jpg")
    assert [path.name for path in drawn_path.parent.iterdir()] == [drawn_path.name]
