"""Hiding an event, seen from the ordering hook (``select_photo``).

The exclusion list is read on every photo change and the drawn event is reported
back for the main tab, so the plugin is where FR-A/FR-B and the "play this
event" button meet the frame.

These tests use an in-memory index rather than the engine's own
:class:`~epiframe.photos.index.PhotoIndex`: the exclusion behaviour is the
plugin's, and the engine's index needs SQLite 3.35+ (its tests skip on an older
host, see ``test_ordering_hook.py``). What is tested here must run everywhere.
"""

from __future__ import annotations

import importlib
import json
from datetime import datetime, timedelta

import pytest
from epiframe.photos.model import Photo
from epiframe.photos.selection import Selection

from plugins.phrame_common.exclusions import add_exclusion, remove_exclusion
from plugins.phrame_common.focus import read_current_event, read_focus, write_focus

TAKEN = datetime(2026, 7, 12, 14, 30)


class FakeIndex:
    """The two calls the ordering plugin makes on the photo index.

    ``candidates`` and ``count`` are the whole of it -- the plugin never writes to
    the index (the window lives in the process, ADR 0018). ``calls`` counts the
    grouping rebuilds, which is what the cache is there to avoid.
    """

    def __init__(self, photos: list[Photo]) -> None:
        self.photos = photos
        self.calls = 0

    def candidates(self, selection: Selection) -> list[Photo]:
        self.calls += 1
        return list(self.photos)

    def count(self, selection: Selection) -> int:
        return len(self.photos)


def library() -> list[Photo]:
    """Two events of very different sizes, and one photo with no event.

    The small one (``wedding``) is what a frame would show rarely: if it appears
    at all after being hidden, the filter let it through.
    """
    photos = [
        Photo(
            f"/photos/wedding/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="wedding"
        )
        for i in range(3)
    ]
    photos += [
        Photo(
            f"/photos/holiday/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i), event="holiday"
        )
        for i in range(40)
    ]
    photos.append(Photo("/photos/loose.jpg", "Local", TAKEN, event=""))
    return photos


@pytest.fixture
def frame(tmp_path, monkeypatch):
    """A frame that has just booted: an empty window, an empty grouping cache, and
    all three files between it and the phone in the test's own directory."""
    ordering = importlib.import_module("plugins.phrame_ordering._plugin")
    ordering._WINDOW.clear()
    ordering._GROUPS = None
    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(tmp_path / "excluded.json"))
    monkeypatch.setenv("PHRAME_CURRENT_EVENT", str(tmp_path / "current.json"))
    return ordering


def draw(plugin, index, count: int, *, previous: bool = False) -> list[Photo | None]:
    """``count`` photo changes. Each one is a fresh call into the plugin, like the
    engine's per-change hook; the window and the grouping live in the process."""
    return [plugin.select_photo(index, Selection(), None, previous) for _ in range(count)]


def events(photos: list[Photo | None]) -> set[str]:
    return {photo.event or "" for photo in photos if photo is not None}


def test_a_hidden_event_is_never_drawn(frame, phrame_plugin, tmp_path):
    """FR-A: hiding an event stops it being shown -- not just the next batch, but
    every later draw."""
    add_exclusion("wedding", tmp_path / "excluded.json")
    drawn = draw(phrame_plugin("phrame_ordering"), FakeIndex(library()), 30)
    assert "wedding" not in events(drawn)
    assert all(photo is not None for photo in drawn)


def test_the_photos_without_an_event_can_be_hidden_too(frame, phrame_plugin, tmp_path):
    """The empty name is the group of photos whose folder gives no event."""
    add_exclusion("", tmp_path / "excluded.json")
    drawn = draw(phrame_plugin("phrame_ordering"), FakeIndex(library()), 30)
    assert "" not in events(drawn)


def test_hiding_an_event_takes_effect_at_the_next_photo_change(frame, phrame_plugin, tmp_path):
    """The grouping is cached across photo changes because rebuilding it costs
    seconds, so the exclusion list has to be part of the cache key -- otherwise a
    hidden event comes back out of the cache until the service restarts."""
    plugin = phrame_plugin("phrame_ordering")
    index = FakeIndex(library())
    draw(plugin, index, 1)  # warm the cache with the event still visible
    add_exclusion("wedding", tmp_path / "excluded.json")
    assert "wedding" not in events(draw(plugin, index, 20))


def test_showing_an_event_again_is_seen_at_the_next_photo_change(frame, phrame_plugin, tmp_path):
    """The other half of the key: showing an event again must not wait for a
    restart either. The big event is hidden and shown back, so the assertion is
    about the draw and not about luck."""
    path = tmp_path / "excluded.json"
    plugin = phrame_plugin("phrame_ordering")
    index = FakeIndex(library())
    add_exclusion("holiday", path)
    assert "holiday" not in events(draw(plugin, index, 10))
    remove_exclusion("holiday", path)
    assert "holiday" in events(draw(plugin, index, 10))


def test_an_excluded_focus_is_over(frame, phrame_plugin, tmp_path):
    """Hiding the event the owner is looking at alone ends the visit: the request
    is dropped and the library goes on without it."""
    add_exclusion("wedding", tmp_path / "excluded.json")
    write_focus("wedding")
    drawn = draw(phrame_plugin("phrame_ordering"), FakeIndex(library()), 10)
    assert read_focus() is None, "the visit to a hidden event is still on file"
    assert "wedding" not in events(drawn)


def test_a_hidden_run_does_not_come_back_from_the_window(frame, phrame_plugin, tmp_path):
    """The recent window already holds runs; a hidden event's run has to leave it,
    or "previous" would walk back into the event the owner just hid."""
    plugin = phrame_plugin("phrame_ordering")
    index = FakeIndex(library())
    draw(plugin, index, 12)  # fill the window with runs
    add_exclusion("holiday", tmp_path / "excluded.json")
    assert "holiday" not in events(draw(plugin, index, 30, previous=True))


def window_runs(ordering) -> list[str]:
    """The events of the runs in the process state, oldest first."""
    return [row[0] for row in json.loads(ordering._WINDOW["window"])["batches"]]


def test_a_plugin_built_again_sees_what_was_hidden(frame, phrame_plugin, tmp_path):
    """The engine builds the plugin again for every photo change's prepare step
    (engine patch 0013) while the window and the grouping live on in the process.

    So a rebuilt instance has to do two things at once: carry the window over --
    the runs already drawn, cursors and all -- and read the exclusion list afresh,
    so the run of a hidden event leaves the window it is sitting in.
    """
    index = FakeIndex(library())
    first = phrame_plugin("phrame_ordering")
    # which event a draw picks is random (the policy's own RNG), so wait for the
    # window to hold a run of the event about to be hidden *and* runs that have to
    # survive it -- otherwise neither half of the assertion means anything
    for _ in range(40):
        first.select_photo(index, Selection(), None)
        runs = window_runs(frame)
        if "holiday" in runs and len(set(runs)) > 1:
            break
    else:
        pytest.fail("the window never held both a hidden and a kept run")
    carried = window_runs(frame)
    kept_events = {event for event in carried if event != "holiday"}

    add_exclusion("holiday", tmp_path / "excluded.json")
    second = phrame_plugin("phrame_ordering")
    photo = second.select_photo(index, Selection(), None)

    assert photo is not None, "the rebuilt plugin had nothing to draw"
    assert photo.event != "holiday", "the rebuilt plugin drew a hidden event"
    runs = window_runs(frame)
    assert "holiday" not in runs, "the hidden event's run is still in the window"
    # the window came over with it: the runs that were there before are still there
    assert kept_events <= set(runs), "the rebuilt plugin started over instead of carrying"


def test_excluding_every_event_does_not_blank_the_frame(frame, phrame_plugin, tmp_path):
    """FR-B: the frame keeps showing photos when every event is excluded."""
    for event in ("wedding", "holiday", ""):
        add_exclusion(event, tmp_path / "excluded.json")
    drawn = draw(phrame_plugin("phrame_ordering"), FakeIndex(library()), 20)
    assert all(photo is not None for photo in drawn), "the frame went blank"
    assert events(drawn)


def test_the_drawn_event_is_reported_for_the_main_tab(frame, phrame_plugin):
    """ "Play this event" needs the event of the photo on screen. The ordering
    plugin knows it, so it reports it in tmpfs instead of the engine growing an
    endpoint (ADR 0020 keeps the patch series small)."""
    plugin = phrame_plugin("phrame_ordering")
    index = FakeIndex(library())
    assert read_current_event() is None
    photo = plugin.select_photo(index, Selection(), None)
    assert photo is not None
    drawn = read_current_event()
    assert drawn is not None
    assert drawn.event == (photo.event or "")
    assert drawn.photo == photo.id
    # and it follows the photo actually on screen. The draw is random -- the
    # novelty floor keeps it genuinely random -- so the same photo can come up
    # again; step until it actually changes. The report must follow whatever
    # photo is on screen, and this keeps the test about a real change rather
    # than about the draw happening to differ on the first try.
    later = photo
    for _ in range(100):
        later = plugin.select_photo(index, Selection(), None)
        if later != photo:
            break
    assert later is not None and later != photo
    drawn = read_current_event()
    assert drawn is not None and drawn.photo == later.id


def test_a_focused_event_reports_its_position(frame, phrame_plugin):
    """While one event plays, the main tab shows the drawn photo's place in it
    ("1 / 3"). The plugin knows the walk position, so it reports it with the
    event; a library draw reports no position, and the ordinal advances with
    each photo of the event."""
    plugin = phrame_plugin("phrame_ordering")
    index = FakeIndex(library())
    # a library draw has no position
    plugin.select_photo(index, Selection(), None)
    drawn = read_current_event()
    assert drawn is not None and drawn.position is None and drawn.total is None
    # focusing an event reports the ordinal within it: wedding has three photos
    write_focus("wedding")
    first = plugin.select_photo(index, Selection(), None)
    assert first is not None and first.event == "wedding"
    drawn = read_current_event()
    assert drawn is not None and (drawn.position, drawn.total) == (1, 3)
    # the next photo of the event advances the ordinal
    second = plugin.select_photo(index, Selection(), None)
    assert second is not None and second.event == "wedding"
    drawn = read_current_event()
    assert drawn is not None and (drawn.position, drawn.total) == (2, 3)


def test_the_grouping_is_still_only_rebuilt_when_it_must(frame, phrame_plugin):
    """Hiding must not cost the cache: twenty photo changes over an unchanged
    library fetch the selection once."""
    index = FakeIndex(library())
    draw(phrame_plugin("phrame_ordering"), index, 20)
    assert index.calls == 1
