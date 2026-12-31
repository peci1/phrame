"""The ordering hook: the engine's select_photo seam and the plugin's use.

Engine patch 0008 adds the ``select_photo`` hook (``Flow._next`` asks it before
the engine's own pick, ADR 0014) and ``PhotoIndex.candidates()``. The photo
change runs in the service process (engine patch 0013), so the plugin keeps its
recent window in the process (a module-level dict, ADR 0018) — no file, no SD
write; these tests simulate a fresh update per change with a fresh plugin
instance and reset the window between them. They run against the engine from
the ``vendor/epiframe`` submodule (the venv carries it; ``uv sync`` installs
it from there).
"""

from __future__ import annotations

import importlib
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from epiframe.photos.index import CONVERTED, PhotoIndex
from epiframe.photos.model import Photo
from epiframe.photos.selection import Selection

TAKEN = datetime(2026, 7, 12, 14, 30)

# The engine's photo index needs SQLite 3.35+ (its own floor); on an older
# host these tests skip instead of failing.
NEEDS_NEW_SQLITE = pytest.mark.skipif(
    sqlite3.sqlite_version_info < (3, 35, 0),
    reason="the photo index needs SQLite 3.35+ (the engine's floor)",
)


def build_index(tmp_path: Path, photos: list[Photo]) -> Path:
    db = tmp_path / "photos.db"
    with PhotoIndex(db) as index:
        index.replace_source("Local", photos)
    return db


@NEEDS_NEW_SQLITE
def test_candidates_returns_the_selection(tmp_path: Path):
    photos = [
        Photo(f"/photos/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i)) for i in range(5)
    ]
    db = build_index(tmp_path, photos)
    with PhotoIndex(db) as index:
        assert [photo.id for photo in index.candidates(Selection())] == [
            photo.id for photo in photos
        ]


@NEEDS_NEW_SQLITE
def test_candidates_respect_the_conversion_gate(tmp_path: Path):
    photos = [
        Photo(f"/photos/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i)) for i in range(5)
    ]
    db = tmp_path / "photos.db"
    with PhotoIndex(db) as index:
        index.replace_source("Local", photos)
        index.set_conversion(photos[1], CONVERTED, fingerprint="fp1")
        index.set_conversion(photos[3], CONVERTED, fingerprint="fp1")
        gated = index.candidates(Selection(converted_under="fp1"))
        assert [photo.id for photo in gated] == [photos[1].id, photos[3].id]


@NEEDS_NEW_SQLITE
def test_keep_sources_prunes_everything_not_enabled(tmp_path: Path):
    """No reserved-source exception any more (patch 0009 is gone with the
    window, ADR 0018): a ``_``-prefixed ``source_state`` entry is pruned like
    any other, so nothing may rely on ``source_state`` for its memory."""
    db = build_index(tmp_path, [Photo("/a.jpg", "Local", TAKEN)])
    with PhotoIndex(db) as index:
        index.set_source_state("_phrame_ordering", {"window": "w", "cursors": "{}"})
        index.set_source_state("Local", {"last": "l"})
        index.set_source_state("Drive", {"last": "d"})
        index.keep_sources(["Local"])
        assert index.source_state("_phrame_ordering") == {}
        assert index.source_state("Local") == {"last": "l"}
        assert index.source_state("Drive") == {}


@NEEDS_NEW_SQLITE
def test_plugin_select_photo_walks_the_window(tmp_path: Path, phrame_plugin):
    ordering = importlib.import_module("plugins.phrame_ordering._plugin")
    ordering._WINDOW.clear()  # a fresh service process starts with an empty window
    photos = [
        Photo(f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i))
        for i in range(30)
    ]
    db = build_index(tmp_path, photos)

    # a fresh plugin per call, like the fresh update per photo change; the
    # window lives in the process (the module), so it survives the new instance
    with PhotoIndex(db) as index:
        first = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
        assert first is not None
        assert ordering._WINDOW  # the window is kept in the process, not a file
        second = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
        assert second is not None and second != first
        back = phrame_plugin("phrame_ordering").select_photo(
            index, Selection(), None, previous=True
        )
        assert back == first
        # the window never touches the photo index (ADR 0018: no SD writes)
        assert index.source_state("_phrame_ordering") == {}


@pytest.fixture
def focused(tmp_path, monkeypatch):
    """A focus file in the test's own directory, and a fresh service process.

    The window and the event grouping are process state (ADR 0018), so both are
    cleared: every test starts as a frame that has just booted.
    """
    import importlib

    from plugins.phrame_common.focus import read_focus, write_focus

    ordering = importlib.import_module("plugins.phrame_ordering._plugin")
    ordering._WINDOW.clear()
    ordering._GROUPS = None
    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    return write_focus, read_focus


@NEEDS_NEW_SQLITE
def test_plugin_shows_only_the_focused_event(tmp_path: Path, phrame_plugin, focused):
    """The phone asked to see one event: every photo comes from it, whatever the
    recency draw would have chosen."""
    write_focus, read_focus = focused
    photos = [
        Photo(f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="w")
        for i in range(3)
    ] + [
        Photo(f"/photos/holiday/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="h")
        for i in range(30)
    ]
    db = build_index(tmp_path, photos)
    write_focus("h")

    with PhotoIndex(db) as index:
        for _ in range(30):
            photo = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
            assert photo is not None
            assert photo.event == "h", f"the visit was interrupted by {photo.id}"
        # the request is still on file: the visit is not over
        assert read_focus().event == "h"


@NEEDS_NEW_SQLITE
def test_focus_serves_an_event_the_conversion_gate_hides(tmp_path: Path, phrame_plugin, focused):
    """The pre-convert gate (``converted_under``) limits the candidates to the
    photos the watcher has converted under the current conversion. An event the
    watcher has not reconversioned yet -- an older event after a caption or
    layout change -- would have an empty group, and "play this event" would find
    nothing to draw (the frame's case while the cache rebuilds). A focus serves
    the event's photos whatever their conversion state; the engine converts an
    unconverted one on the fly, so the visit always has its event."""
    write_focus, read_focus = focused
    photos = [
        Photo(f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="w")
        for i in range(3)
    ] + [
        Photo(f"/photos/holiday/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="h")
        for i in range(3)
    ]
    db = tmp_path / "photos.db"
    with PhotoIndex(db) as index:
        index.replace_source("Local", photos)
        # the watcher has converted only the wedding photos under the current
        # fingerprint; the focused holiday event is entirely ahead of it
        for photo in photos[:3]:
            index.set_conversion(photo, CONVERTED, fingerprint="fp1")
    write_focus("h")

    gated = Selection(converted_under="fp1")
    with PhotoIndex(db) as index:
        drawn = [
            phrame_plugin("phrame_ordering").select_photo(index, gated, None) for _ in range(3)
        ]
        assert all(photo is not None for photo in drawn), "the focus served nothing"
        assert {photo.event for photo in drawn} == {"h"}, (
            "the focus served the gated event instead of the focused one"
        )
        # the visit is not over: the request is still on file
        assert read_focus().event == "h"


@NEEDS_NEW_SQLITE
def test_normal_playback_stays_gated(tmp_path: Path, phrame_plugin, focused):
    """Without a focus the pre-convert gate still applies: a photo change draws
    only the photos the watcher has converted, so it never converts -- the whole
    point of the pre-convert cache. Ungating belongs to the focus alone."""
    _write_focus, _read_focus = focused  # no focus written
    photos = [
        Photo(f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="w")
        for i in range(3)
    ] + [
        Photo(f"/photos/holiday/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="h")
        for i in range(3)
    ]
    db = tmp_path / "photos.db"
    with PhotoIndex(db) as index:
        index.replace_source("Local", photos)
        for photo in photos[:3]:
            index.set_conversion(photo, CONVERTED, fingerprint="fp1")

    gated = Selection(converted_under="fp1")
    with PhotoIndex(db) as index:
        for _ in range(5):
            photo = phrame_plugin("phrame_ordering").select_photo(index, gated, None)
            assert photo is not None
            assert photo.event == "w", "an unconverted photo was drawn"


@NEEDS_NEW_SQLITE
def test_plugin_ends_the_visit_when_the_event_runs_out(tmp_path: Path, phrame_plugin, focused):
    """A focus is a visit, not a setting: when the event is exhausted the request
    is dropped and the library carries on instead of showing nothing."""
    write_focus, read_focus = focused
    photos = [
        Photo(f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="w")
        for i in range(2)
    ] + [
        Photo(f"/photos/holiday/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="h")
        for i in range(10)
    ]
    db = build_index(tmp_path, photos)
    write_focus("w")

    with PhotoIndex(db) as index:
        first = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
        second = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
        assert {first.event, second.event} == {"w"}
        # the event has no third photo: the visit ends, the request is dropped
        # and the library carries on -- which event the draw picks next is the
        # recency draw's business, but the frame must not go on showing "w"
        # forever nor show nothing at all
        later = [
            phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
            for _ in range(10)
        ]
        assert read_focus() is None
        assert all(photo is not None for photo in later)
        assert {photo.event for photo in later} - {"w"}, "stuck on the finished event"


@NEEDS_NEW_SQLITE
def test_a_focused_visit_works_in_linear_mode_too(tmp_path: Path, phrame_plugin, focused):
    """ "Play this event" is a request about *what* to show, so it is honoured
    even with ``Filtering.randomize`` off -- where the engine would otherwise
    walk the library in order and the visit would be invisible.

    When the visit ends the engine picks again, because the owner asked for
    order: the plugin must not draw a batch on their behalf.
    """
    write_focus, read_focus = focused
    photos = [
        Photo(f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="w")
        for i in range(2)
    ] + [
        Photo(f"/photos/holiday/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="h")
        for i in range(10)
    ]
    db = build_index(tmp_path, photos)
    plugin = phrame_plugin("phrame_ordering")
    plugin.global_config.set("randomize", "0")  # the input daemon's linear key
    write_focus("w")

    with PhotoIndex(db) as index:
        first = plugin.select_photo(index, Selection(), None)
        assert first is not None and first.event == "w"
        second = plugin.select_photo(index, Selection(), None)
        assert second is not None and second.event == "w"
        # the event is exhausted: the visit ends and the engine picks again
        assert plugin.select_photo(index, Selection(), None) is None
        assert read_focus() is None


@NEEDS_NEW_SQLITE
def test_plugin_prev_walks_inside_the_focused_event(tmp_path: Path, phrame_plugin, focused):
    write_focus, _read_focus = focused
    photos = [
        Photo(f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="w")
        for i in range(5)
    ]
    db = build_index(tmp_path, photos)
    write_focus("w")

    with PhotoIndex(db) as index:
        first = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
        second = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
        assert second.created > first.created  # chronological inside the visit
        back = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None, True)
        assert back == first  # prev steps back to the photo just shown


@NEEDS_NEW_SQLITE
def test_prev_on_the_first_photo_of_a_focused_event_stays_inside_it(
    tmp_path: Path, phrame_plugin, focused
):
    """The frame's case: a prev tap (the panel's left zone) while the first
    photo of a focused event is on screen must not leave the event. It used to
    report "nothing", which handed the choice to the engine's own draw -- a
    photo of another event right after the focused one."""
    write_focus, read_focus = focused
    photos = [
        Photo(f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="w")
        for i in range(5)
    ] + [
        Photo(f"/photos/holiday/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="h")
        for i in range(3)
    ]
    db = build_index(tmp_path, photos)
    write_focus("w")

    with PhotoIndex(db) as index:
        first = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
        assert first is not None and first.event == "w"
        # prev on the first photo stays on it, and the visit goes on
        again = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None, True)
        assert again is not None and again == first
        focus = read_focus()
        assert focus is not None and focus.event == "w"


@NEEDS_NEW_SQLITE
def test_prev_on_a_focused_event_without_photos_ends_the_visit(
    tmp_path: Path, phrame_plugin, focused
):
    """A focus whose event has no photos must not defer to the engine's draw
    either: like a run-out, the visit ends and the library carries on."""
    write_focus, read_focus = focused
    photos = [
        Photo(f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="w")
        for i in range(3)
    ]
    db = build_index(tmp_path, photos)
    write_focus("gone")  # no photo carries this event

    with PhotoIndex(db) as index:
        photo = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None, True)
        assert read_focus() is None  # the visit ended, like a run-out does
        assert photo is not None and photo.event == "w"  # the library carries on


@pytest.fixture
def jumping(tmp_path, monkeypatch):
    """The focus and nav request files in the test's own directory, and a fresh
    service process -- the two tmpfs seams the First/Last jump rides on."""
    from plugins.phrame_common.focus import write_focus
    from plugins.phrame_common.nav import clear_nav, read_nav, write_nav

    ordering = importlib.import_module("plugins.phrame_ordering._plugin")
    ordering._WINDOW.clear()
    ordering._GROUPS = None
    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    monkeypatch.setenv("PHRAME_NAV", str(tmp_path / "nav.json"))
    return write_focus, write_nav, clear_nav, read_nav


@NEEDS_NEW_SQLITE
def test_first_jump_shows_the_events_oldest_photo(tmp_path: Path, phrame_plugin, jumping):
    """The held Back key / the phone's First button inside a focused event."""
    write_focus, write_nav, _clear_nav, read_nav = jumping
    photos = [
        Photo(f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="w")
        for i in range(5)
    ]
    db = build_index(tmp_path, photos)
    write_focus("w")
    write_nav("first")

    with PhotoIndex(db) as index:
        photo = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
        assert photo == photos[0]  # the oldest, not wherever the walk stood
        assert read_nav() is None  # consumed: the next change walks on
        second = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
        assert second == photos[1]  # the walk continues from the jump


@NEEDS_NEW_SQLITE
def test_last_jump_shows_the_events_newest_photo(tmp_path: Path, phrame_plugin, jumping):
    from plugins.phrame_common.focus import read_focus

    write_focus, write_nav, _clear_nav, _read_nav = jumping
    photos = [
        Photo(f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="w")
        for i in range(5)
    ]
    db = build_index(tmp_path, photos)
    write_focus("w")
    write_nav("last")

    with PhotoIndex(db) as index:
        photo = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
        assert photo == photos[-1]
        # the visit is at its end: the next change finishes it and the library
        # carries on (which photo that is, is the recency draw's business)
        assert phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
        assert read_focus() is None


@NEEDS_NEW_SQLITE
def test_a_jump_without_a_focus_is_a_plain_step(tmp_path: Path, phrame_plugin, jumping):
    """The buttons are hidden without a focus, so only a held key can land
    here: it must degrade to the normal step, never fail."""
    _write_focus, write_nav, _clear_nav, read_nav = jumping
    photos = [
        Photo(f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="w")
        for i in range(3)
    ]
    db = build_index(tmp_path, photos)
    write_nav("first")

    with PhotoIndex(db) as index:
        photo = phrame_plugin("phrame_ordering").select_photo(index, Selection(), None)
        assert photo is not None  # the library goes on
        assert read_nav() is None  # and the request is consumed, not held over


@NEEDS_NEW_SQLITE
def test_plugin_defers_in_recency_random(tmp_path: Path, phrame_plugin):
    plugin = phrame_plugin("phrame_ordering")
    plugin.config.set("mode", "recency_random")
    db = build_index(tmp_path, [Photo("/a.jpg", "Local", TAKEN)])
    with PhotoIndex(db) as index:
        # the engine's own pick stays in charge: the hook returns None
        assert plugin.select_photo(index, Selection(), None) is None
