"""The ``photos.event`` column, the ``sync_events`` hook and the ordering
plugin's event derivation.

The engine stores an optional event per photo (schema 6) that a plugin fills at
sync time; the engine never reads it. The phrame ordering plugin fills it from
the folder structure so the ordering policy can group the library with an
indexed ``GROUP BY`` instead of re-deriving the event per photo change. These
tests run against the engine from the ``vendor/epiframe`` submodule (the venv
carries it; ``uv sync`` installs it from there).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import pytest
from epiframe.photos.index import PhotoIndex
from epiframe.photos.model import Photo

TAKEN = datetime(2026, 7, 12, 14, 30)

# The engine's photo index needs SQLite 3.35+ (its own floor); on an older
# host these tests skip instead of failing.
NEEDS_NEW_SQLITE = pytest.mark.skipif(
    sqlite3.sqlite_version_info < (3, 35, 0),
    reason="the photo index needs SQLite 3.35+ (the engine's floor)",
)


def index_with(tmp_path: Path, photos: list[Photo]) -> PhotoIndex:
    index = PhotoIndex(tmp_path / "photos.db")
    index.replace_source("Local", photos)
    return index


@NEEDS_NEW_SQLITE
def test_photo_carries_an_optional_event() -> None:
    plain = Photo("a.jpg", "Local", TAKEN)
    assert plain.event is None
    assert Photo("a.jpg", "Local", TAKEN, event="Trip").event == "Trip"


@NEEDS_NEW_SQLITE
def test_set_events_writes_only_changes(tmp_path: Path) -> None:
    index = index_with(tmp_path, [Photo("a/b.jpg", "Local", TAKEN)])
    first = index.set_events("Local", {"a/b.jpg": "Trip"})
    assert first == 1
    # the same event again: no write (the SD card, ADR 0018)
    assert index.set_events("Local", {"a/b.jpg": "Trip"}) == 0
    # a different event: one write
    assert index.set_events("Local", {"a/b.jpg": "Other"}) == 1
    assert index.events("Local") == {"a/b.jpg": "Other"}
    index.close()


@NEEDS_NEW_SQLITE
def test_photo_ids_lists_the_source(tmp_path: Path) -> None:
    index = index_with(tmp_path, [Photo("a.jpg", "Local", TAKEN), Photo("b.jpg", "Local", TAKEN)])
    assert index.photo_ids("Local") == ["a.jpg", "b.jpg"]
    index.close()


@NEEDS_NEW_SQLITE
def test_event_survives_a_resync(tmp_path: Path) -> None:
    # a resync rewrites the rows through ``incoming``; the event rides along
    index = index_with(tmp_path, [Photo("a/b.jpg", "Local", TAKEN)])
    index.set_events("Local", {"a/b.jpg": "Trip"})
    index.replace_source("Local", [Photo("a/b.jpg", "Local", TAKEN, event="Trip")])
    assert index.events("Local") == {"a/b.jpg": "Trip"}
    index.close()


@NEEDS_NEW_SQLITE
def test_the_index_runs_in_wal_mode(tmp_path: Path) -> None:
    """Three processes share this index -- the service, the background indexing
    and the pre-convert watcher -- so it runs in WAL mode, where readers coexist
    with the single writer. The default rollback journal had them locking each
    other out until the service hung mid-change (engine patch 0024). WAL is
    persistent in the file, so a fresh connection reports it too."""
    index = index_with(tmp_path, [Photo("a/b.jpg", "Local", TAKEN)])
    index.close()
    check = sqlite3.connect(tmp_path / "photos.db")
    try:
        assert check.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        check.close()


@NEEDS_NEW_SQLITE
def test_sync_events_derives_a_remote_event_from_the_recorded_path(
    phrame_plugin,
    tmp_path: Path,  # noqa: ANN001
) -> None:
    """A remote source's photo id is an opaque cloud id, so it records the
    photo's folder path while it lists (engine patch 0028) and the hook derives
    the event from that path -- the same rules (depth=path, DCIM/photos ignored)
    a local photo's path is derived with."""
    from epiframe.photos.index import PHOTO_PATH_KEY

    index = PhotoIndex(tmp_path / "photos.db")
    index.replace_source("Drive", [Photo("d1", "Drive", TAKEN), Photo("d2", "Drive", TAKEN)])
    index.set_source_state(
        "Drive",
        {
            PHOTO_PATH_KEY + "d1": "Martin/Izrael/x.jpg",
            PHOTO_PATH_KEY + "d2": "DCIM/y.jpg",  # an ignored folder carries no event
        },
    )

    phrame_plugin("phrame_ordering").sync_events(index, "Drive")
    assert index.events("Drive") == {"d1": "Martin - Izrael", "d2": ""}
    index.close()


@NEEDS_NEW_SQLITE
def test_inheritable_events_crosses_the_sources(tmp_path: Path) -> None:
    """The 2026-12-30 frame case: the same photo indexed from a folder (its
    event comes from the folder) and from a flat cloud listing (no folders, no
    event). The copy without an event takes the event of the duplicate that has
    one, so the draw and the Sources tab see one event instead of a folder
    event plus an anonymous pile."""
    from epiframe.photos.model import duplicate_signature

    index = PhotoIndex(tmp_path / "photos.db")
    sig = duplicate_signature("a.jpg", 1000)
    index.replace_source("Local", [Photo("/photos/Trip/a.jpg", "Local", TAKEN, signature=sig)])
    index.replace_source("Drive", [Photo("d1", "Drive", TAKEN, signature=sig)])
    index.set_events("Local", {"/photos/Trip/a.jpg": "Trip"})
    index.set_events("Drive", {"d1": ""})
    assert index.inheritable_events("Drive") == {"d1": "Trip"}
    # a photo already settled on an event is not offered, not overwritten
    index.set_events("Drive", {"d1": "Own"})
    assert index.inheritable_events("Drive") == {}
    index.close()


@NEEDS_NEW_SQLITE
def test_inheritable_events_pick_is_deterministic(tmp_path: Path) -> None:
    """Two duplicates carry different events: the first in name order wins, so
    the choice is stable across syncs and reboots -- it does not follow whichever
    source happened to sync last."""
    from epiframe.photos.model import duplicate_signature

    index = PhotoIndex(tmp_path / "photos.db")
    sig = duplicate_signature("a.jpg", 1000)
    index.replace_source("Zebra", [Photo("z", "Zebra", TAKEN, signature=sig)])
    index.replace_source("Alpha", [Photo("a", "Alpha", TAKEN, signature=sig)])
    index.replace_source("Drive", [Photo("d", "Drive", TAKEN, signature=sig)])
    index.set_events("Zebra", {"z": "Z-event"})
    index.set_events("Alpha", {"a": "A-event"})
    assert index.inheritable_events("Drive") == {"d": "A-event"}
    index.close()


@NEEDS_NEW_SQLITE
def test_inheritable_events_need_a_signature(tmp_path: Path) -> None:
    """A photo without a signature is never a duplicate of anything -- it keeps
    its (missing) event instead of borrowing one by coincidence."""
    index = PhotoIndex(tmp_path / "photos.db")
    index.replace_source("Drive", [Photo("d", "Drive", TAKEN)])
    index.set_events("Drive", {"d": ""})
    assert index.inheritable_events("Drive") == {}
    index.close()


@NEEDS_NEW_SQLITE
def test_sync_events_inherits_across_sources(
    phrame_plugin,
    tmp_path: Path,  # noqa: ANN001
) -> None:
    """The ordering plugin's sync_events runs both passes: the folder derivation
    for new photos, then inheritance for the photos still without an event
    (engine patch 0027). A cloud photo settled on "no event" on an earlier sync
    takes the folder event of its duplicate when the plugin runs again."""
    index = PhotoIndex(tmp_path / "photos.db")
    from epiframe.photos.model import duplicate_signature

    sig = duplicate_signature("a.jpg", 1000)
    index.replace_source("Local", [Photo("/photos/Trip/a.jpg", "Local", TAKEN, signature=sig)])
    index.replace_source("Drive", [Photo("d1", "Drive", TAKEN, signature=sig)])
    index.set_events("Local", {"/photos/Trip/a.jpg": "Trip"})
    index.set_events("Drive", {"d1": ""})

    phrame_plugin("phrame_ordering").sync_events(index, "Drive")
    assert index.events("Drive") == {"d1": "Trip"}
    # and a second run writes nothing (the SD card, ADR 0018)
    assert phrame_plugin("phrame_ordering").sync_events(index, "Drive") is None
    assert index.events("Drive") == {"d1": "Trip"}
    index.close()


@NEEDS_NEW_SQLITE
def test_inheritance_invalidates_the_grouping_cache(
    phrame_plugin,
    tmp_path: Path,  # noqa: ANN001
) -> None:
    """The grouping cache is keyed by the gated count and the config, not by
    events (ADR 0014), so the hook that changes events must drop it: a batch of
    inherited events would otherwise sit in the stale grouping -- the library
    still drawn as "(bez názvu)" -- until the next photo is converted."""
    from epiframe.photos.model import duplicate_signature

    from plugins.phrame_ordering import _plugin

    index = PhotoIndex(tmp_path / "photos.db")
    sig = duplicate_signature("a.jpg", 1000)
    index.replace_source("Local", [Photo("/photos/Trip/a.jpg", "Local", TAKEN, signature=sig)])
    index.replace_source("Drive", [Photo("d1", "Drive", TAKEN, signature=sig)])
    index.set_events("Local", {"/photos/Trip/a.jpg": "Trip"})
    index.set_events("Drive", {"d1": ""})

    stale = _plugin._Grouping(key=("stale",), groups={}, by_id={}, excluded=frozenset())
    _plugin._GROUPS = stale
    try:
        phrame_plugin("phrame_ordering").sync_events(index, "Drive")
        assert index.events("Drive") == {"d1": "Trip"}
        assert _plugin._GROUPS is None
    finally:
        _plugin._GROUPS = None
        index.close()


def test_ordering_derives_events_from_folders(tmp_path: Path) -> None:
    # the phrame ordering plugin's sync_events and set_candidates both use
    # derive_event; exercise it directly (no engine needed)
    from plugins.phrame_common.event import derive_event, rules_from_config

    # the same rules the ordering plugin uses (event_depth=path)
    rules = rules_from_config(ignore="", depth="path", overrides="")
    root = "/home/pi/photos-orig"
    # a photo in a subfolder: the folders below the root are the event
    assert derive_event(f"{root}/2024/Wedding/a.jpg", rules, root) == "2024 - Wedding"
    # a photo at the root of the folder has no event (not a made-up bucket)
    assert derive_event(f"{root}/a.jpg", rules, root) is None
    # a remote id with no folders (a Drive file id) has no event
    assert derive_event("1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms", rules, None) is None
