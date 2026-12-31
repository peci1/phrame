"""The excluded events: "never draw this event again".

A curation decision rather than a visit, so it lives on the SD card and outlives
a reboot (:mod:`plugins.phrame_common.exclusions`, ADR 0018). The ordering plugin
reads it on every photo change and the Sources tab writes it, so -- like the
focus -- the file between them is the whole contract and is tested from both
ends.

Every test points the list at its own directory: the frame's own
``/var/lib/phrame`` must never be touched from here.
"""

from __future__ import annotations

import json
import logging

import pytest

from plugins.phrame_common.exclusions import (
    DEFAULT_EXCLUSIONS_FILE,
    add_exclusion,
    excluded_candidates,
    read_excluded,
    remove_exclusion,
)


@pytest.fixture
def exclusions_path(tmp_path, monkeypatch):
    """An exclusion list in the test's own directory, never the frame's."""
    path = tmp_path / "excluded-events.json"
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(path))
    return path


def test_absent_means_nothing_is_excluded(exclusions_path) -> None:
    assert DEFAULT_EXCLUSIONS_FILE.name == "excluded-events.json"
    assert read_excluded() == frozenset()


def test_round_trip(exclusions_path) -> None:
    add_exclusion("Martin - Švýcarsko")
    assert read_excluded() == frozenset({"Martin - Švýcarsko"})


def test_the_list_keeps_the_czech_names_readable(exclusions_path) -> None:
    """The owner can read the file over ssh: real names, not escaped code
    points."""
    add_exclusion("Bartošovi")
    assert "Bartošovi" in exclusions_path.read_text(encoding="utf-8")


def test_the_photos_without_an_event_can_be_hidden_too(exclusions_path) -> None:
    """The empty name is a real group -- the photos whose folder gives no event
    -- and hiding it is a choice like any other."""
    add_exclusion("")
    assert read_excluded() == frozenset({""})


def test_several_events_are_kept_sorted(exclusions_path) -> None:
    """Sorted, so the file reads well and two writes of the same set produce the
    same file."""
    add_exclusion("Martin - ČR")
    add_exclusion("Bartošovi")
    add_exclusion("")
    assert read_excluded() == frozenset({"", "Bartošovi", "Martin - ČR"})
    assert json.loads(exclusions_path.read_text(encoding="utf-8"))["events"] == [
        "",
        "Bartošovi",
        "Martin - ČR",
    ]


def test_hiding_the_same_event_twice_is_not_a_change(exclusions_path) -> None:
    add_exclusion("Martin")
    before = exclusions_path.read_text(encoding="utf-8")
    add_exclusion("Martin")
    assert exclusions_path.read_text(encoding="utf-8") == before


def test_showing_again(exclusions_path) -> None:
    add_exclusion("Martin")
    add_exclusion("Bartošovi")
    remove_exclusion("Martin")
    assert read_excluded() == frozenset({"Bartošovi"})


def test_showing_the_last_one_back_removes_the_file(exclusions_path) -> None:
    """Nothing hidden means no file: an empty list on the SD card is noise the
    frame would read on every photo change."""
    add_exclusion("Martin")
    remove_exclusion("Martin")
    assert not exclusions_path.exists()
    assert read_excluded() == frozenset()


def test_showing_an_event_that_was_not_hidden_is_not_an_error(exclusions_path) -> None:
    remove_exclusion("Martin")
    assert read_excluded() == frozenset()


@pytest.mark.parametrize(
    "content",
    [
        "",  # an empty file
        "not json at all",  # garbage
        '{"event": "Martin"}',  # the focus's shape, not this list's
        '["Martin"]',  # a bare list
        '{"events": "Martin"}',  # a name, not a list of them
        '{"events": [7]}',  # a list of something else
    ],
)
def test_a_list_that_cannot_be_read_excludes_nothing(
    exclusions_path, content: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The plugin reads this on every photo change: a hand-edited or truncated
    file must fall back to the whole library rather than stop the slideshow."""
    exclusions_path.write_text(content, encoding="utf-8")
    with caplog.at_level(logging.INFO):
        assert read_excluded() == frozenset()
    assert caplog.text  # and it says so, rather than failing silently


def test_no_temporary_file_is_left_behind(exclusions_path) -> None:
    add_exclusion("Martin")
    assert [path.name for path in exclusions_path.parent.iterdir()] == [exclusions_path.name]


def test_the_list_is_written_under_a_new_directory(tmp_path, monkeypatch) -> None:
    """The frame's directory may not exist yet on a first hide."""
    path = tmp_path / "state" / "phrame" / "excluded-events.json"
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(path))
    add_exclusion("Martin")
    assert read_excluded() == frozenset({"Martin"})


# ------------------------------------------------------------------ what is drawn


def test_only_the_excluded_events_that_are_there_are_dropped(exclusions_path) -> None:
    """The list outlives the library it was written against: a renamed folder or
    a disconnected source leaves names it still holds."""
    add_exclusion("Martin")
    add_exclusion("Gone - now")
    assert excluded_candidates(["Martin", "Bartošovi"]) == frozenset({"Martin"})


def test_a_list_that_matches_nothing_drops_nothing(exclusions_path) -> None:
    add_exclusion("Gone - now")
    assert excluded_candidates(["Martin", "Bartošovi"]) == frozenset()


def test_excluding_everything_leaves_the_frame_something_to_show(
    exclusions_path, caplog: pytest.LogCaptureFixture
) -> None:
    """FR-B: hiding everything must not blank the frame, so the exclusions are
    ignored -- and the log says why."""
    add_exclusion("Martin")
    add_exclusion("Bartošovi")
    with caplog.at_level(logging.WARNING):
        assert excluded_candidates(["Martin", "Bartošovi"]) == frozenset()
    assert "every event is excluded" in caplog.text
    # and the choice is kept: showing one event again brings the rest back
    remove_exclusion("Bartošovi")
    assert excluded_candidates(["Martin", "Bartošovi"]) == frozenset({"Martin"})


def test_nothing_excluded_is_the_cheap_path(exclusions_path) -> None:
    """The plugin asks on every photo change; an empty list must not do work."""
    assert excluded_candidates(["Martin"]) == frozenset()
    assert not exclusions_path.exists()
