"""The one-shot jump request: "show the event's first/last photo".

The web UI's First/Last buttons and the held TPhat keys write it; the ordering
plugin reads it and deletes it on the next photo change. Separate processes, so
-- exactly like the focus -- the file between them is the whole contract and is
tested from both ends.
"""

from __future__ import annotations

import json

import pytest

from plugins.phrame_common.nav import (
    FIRST,
    LAST,
    NavRequest,
    clear_nav,
    nav_file,
    read_nav,
    write_nav,
)


@pytest.fixture
def nav_path(tmp_path, monkeypatch):
    """A request file in the test's own directory, never the frame's ``/run``."""
    path = tmp_path / "nav-request.json"
    monkeypatch.setenv("PHRAME_NAV", str(path))
    return path


def test_absent_means_no_jump(nav_path) -> None:
    assert nav_path == nav_file()
    assert read_nav() is None


def test_round_trip(nav_path) -> None:
    write_nav(LAST)
    assert read_nav() == NavRequest("last")
    write_nav(FIRST)
    assert read_nav() == NavRequest("first")


def test_clearing(nav_path) -> None:
    write_nav(FIRST)
    clear_nav()
    assert not nav_path.exists()
    assert read_nav() is None


def test_clearing_when_absent_is_not_an_error(nav_path) -> None:
    clear_nav()


def test_a_half_written_file_is_ignored(nav_path) -> None:
    nav_path.write_text('{"kin')
    assert read_nav() is None


def test_a_file_that_is_not_a_request_is_ignored(nav_path) -> None:
    nav_path.write_text(json.dumps(["first"]))
    assert read_nav() is None
    nav_path.write_text(json.dumps({"kind": 7}))
    assert read_nav() is None
    nav_path.write_text(json.dumps({"kind": "middle"}))
    assert read_nav() is None


def test_writing_replaces_the_previous_request(nav_path) -> None:
    write_nav(FIRST)
    write_nav(LAST)
    assert read_nav() == NavRequest("last")
