"""Several local folders, each one source of its own (engine patch 0025).

``local_path`` used to be the only folder the engine indexed and every one of
its photos carried the source name ``Local``. ``extra_local_paths`` adds
further folders -- an SMB mount, a second card -- and the rule that makes that
safe is that **each folder is a source of its own**: its own name, its own scan
state, its own events. Two folders sharing a name would share their
``source_state`` rows and remove each other's photos on every scan.

So what is pinned here:

* the primary folder keeps the name ``Local``, so an index written before there
  were several folders migrates with no photo lost;
* every configured folder is scanned and its photos indexed under its own name,
  with the scan state of one never touching the other's;
* a folder that is gone or not mounted is reported and the other folders go on
  -- a missing NAS must not empty the library of the whole frame;
* no folder takes a name the engine reserves for a source of its own (``Local``,
  ``Drive``), and the same folder configured twice -- however it is spelled -- is
  one source, not two scanning it;
* the plugins derive a photo's event against the root of *that* photo's folder,
  not against the primary one.

Like ``test_ordering_exclusions.py``, these tests use an in-memory index rather
than the engine's :class:`~epiframe.photos.index.PhotoIndex`: what is under test
here is the source iteration, and the engine's index needs SQLite 3.35+, which
skips on an older host.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from epiframe.core.media_types import EXTENSIONS
from epiframe.photos.model import Photo
from epiframe.sources.drive import DRIVE_SOURCE
from epiframe.sources.local import (
    FOLDER_KEY,
    FULL_SCAN_KEY,
    LOCAL_SOURCE,
    SETTINGS_KEY,
    LocalSource,
    local_folders,
)
from epiframe.update import UpdateError
from epiframe.update.sources import Sources, indexing_text

from plugins.phrame_common.event import rules_from_config
from plugins.phrame_common.roots import local_roots, root_of
from plugins.phrame_ordering.policy import event_of, group_by_event

TAKEN = datetime(2026, 7, 12, 14, 30)


def photo(path: str, source: str) -> Photo:
    return Photo(path, source, TAKEN)


def make_tree(root: Path, *files: str) -> None:
    """A folder of the test with ``files`` (``"event/name.jpg"``-shaped) in it."""
    for name in files:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"not a jpeg")


def source(folder: str, name: str) -> LocalSource:
    """A source of ``folder`` under the name ``name``, recursive as the config
    fixture sets it."""
    return LocalSource(folder, True, EXTENSIONS, source=name)


class FakeIndex:
    """The index calls of :class:`LocalSource` and of the sources loop.

    The scan state is keyed by ``(source, key)`` exactly like the ``source_state``
    table -- which is the point: two folders sharing a name would collide here.
    """

    def __init__(self) -> None:
        self.state: dict[tuple[str, str], str] = {}
        self.photos: dict[tuple[str, str], Photo] = {}
        self.kept: list[list[str]] = []

    def batch(self):
        """One transaction; nothing to roll back in a dict."""

        class _Batch:
            def __enter__(self) -> None:
                return None

            def __exit__(self, *rest: object) -> None:
                return None

        return _Batch()

    def count_source(self, name: str) -> int:
        return sum(1 for (source_, _id) in self.photos if source_ == name)

    def source_state(self, name: str) -> dict[str, str]:
        return {key: value for (source_, key), value in self.state.items() if source_ == name}

    def set_source_state(self, name: str, values: dict[str, str]) -> None:
        for key, value in values.items():
            self.state[(name, key)] = value

    def remove_source_state(self, name: str, keys) -> None:
        for key in keys:
            self.state.pop((name, key), None)

    def add_photos(self, photos) -> None:
        for item in photos:
            self.photos[(item.source, item.id)] = item

    def remove_photos(self, name: str, ids) -> None:
        for item_id in ids:
            self.photos.pop((name, item_id), None)

    def child_ids(self, name: str, prefix: str) -> set[str]:
        return {
            item_id
            for (source_, item_id) in self.photos
            if source_ == name and item_id.startswith(prefix)
        }

    def keep_folders(self, name: str, seen) -> None:
        """Photos of a folder that is no longer seen are removed elsewhere."""

    def keep_sources(self, names) -> None:
        self.kept.append(list(names))


class FakePlugins:
    """The plugin manager as far as the sources loop is concerned: no plugin
    sources and no ``sync_events`` hook (the events are tested separately)."""

    def sources(self) -> list:
        return []

    def with_hook(self, name: str) -> list:
        return []


@pytest.fixture
def folders(tmp_path) -> dict[str, Path]:
    """Two folders with the same event name in both -- the case a shared source
    name would merge into one event."""
    paths = {"primary": tmp_path / "primary", "extra": tmp_path / "extra"}
    make_tree(paths["primary"], "Bartošovi/a.jpg", "Martin/b.jpg")
    make_tree(paths["extra"], "Bartošovi/c.jpg", "Slovensko/d.jpg")
    return paths


@pytest.fixture
def config(folders, global_config):
    """The primary folder plus one extra, named ``NAS``."""
    global_config.set("use_local", "1")
    global_config.set("local_path", str(folders["primary"]))
    global_config.set("local_subfolders", "1")
    global_config.set("extra_local_paths", f"{folders['extra']}=NAS")
    return global_config


# ------------------------------------------------------------------ the folders


def test_the_primary_folder_keeps_the_local_name(config, folders):
    """An index written before there were several folders holds its photos under
    ``Local``; renaming the primary folder would lose all of them."""
    assert local_folders(config) == [
        ("Local", str(folders["primary"])),
        ("NAS", str(folders["extra"])),
    ]


def test_an_entry_is_a_path_and_may_name_its_folder(config, folders, global_config):
    global_config.set(
        "extra_local_paths",
        f"{folders['extra']}, ,{folders['primary']}, {folders['extra']}=Share",
    )
    # a bare path takes the folder's own name; an empty entry and a folder that
    # is already configured are skipped
    assert local_folders(global_config) == [
        ("Local", str(folders["primary"])),
        ("extra", str(folders["extra"])),
    ]


def test_a_taken_folder_name_falls_back_to_the_path(tmp_path, global_config):
    """Two folders may not share a name -- they would share their scan state and
    remove each other's photos -- so a name already taken falls back to the
    folder's own path."""
    global_config.set("local_path", str(tmp_path))
    global_config.set("extra_local_paths", f"{tmp_path}/one/nas,{tmp_path}/two/nas")
    assert [name for name, _ in local_folders(global_config)] == [
        "Local",
        "nas",
        f"{tmp_path}/two/nas",
    ]


def test_a_folder_cannot_take_a_name_the_engine_reserves(tmp_path, global_config):
    """``Drive`` is the Google Drive source's name, and a local folder can well
    end up with it: a second card mounted as ``.../Drive``, or a share labelled
    ``Drive``. Under that name the folder's photos would be indexed as Drive's
    and the next Drive listing would remove them again, the two sources fighting
    over one scan state -- so a reserved name falls back to the whole path,
    which is unique."""
    global_config.set("local_path", str(tmp_path / "primary"))
    global_config.set(
        "extra_local_paths",
        f"{tmp_path}/card/Drive,{tmp_path}/one/Drive={DRIVE_SOURCE}",
    )
    assert [name for name, _ in local_folders(global_config)] == [
        "Local",
        f"{tmp_path}/card/Drive",
        f"{tmp_path}/one/Drive",
    ]


def test_a_folder_is_stored_the_way_the_source_normalizes_it(config, folders, global_config):
    """``LocalSource`` scans ``os.path.normpath(directory)``, so the folder list
    hands it the same spelling: a trailing slash in the configuration is not a
    second folder."""
    global_config.set("extra_local_paths", f"{folders['extra']}/=NAS")
    assert local_folders(global_config) == [
        ("Local", str(folders["primary"])),
        ("NAS", str(folders["extra"])),
    ]


def test_the_same_folder_is_configured_once_however_it_is_spelled(config, folders, global_config):
    """A folder configured twice is scanned twice and every one of its photos is
    indexed twice, so an entry that is already configured is skipped -- spelled
    the same way or not, and whether it is the primary folder or not."""
    global_config.set(
        "extra_local_paths",
        f"{folders['extra']}=NAS,{folders['extra']}/,{folders['primary']}/,",
    )
    assert [name for name, _ in local_folders(global_config)] == ["Local", "NAS"]


# ------------------------------------------------------- one source per folder


def test_each_folder_is_scanned_under_its_own_name(config):
    index = FakeIndex()
    Sources(config, FakePlugins(), lambda: None).sync(index)

    by_source: dict[str, set[str]] = {}
    for name, item_id in index.photos:
        by_source.setdefault(name, set()).add(os.path.basename(item_id))
    assert by_source == {"Local": {"a.jpg", "b.jpg"}, "NAS": {"c.jpg", "d.jpg"}}
    # both names stay in the index, so neither folder's photos are removed
    assert index.kept == [["Local", "NAS"]]


def test_the_folders_do_not_share_their_scan_state(folders, global_config):
    """The point of naming every folder: the folder rows and the last-full-scan
    timestamp belong to a source, so a scan of one folder neither clears the
    other's state nor makes its full scan due again."""
    index = FakeIndex()
    now = TAKEN
    for name, folder in (("Local", folders["primary"]), ("NAS", folders["extra"])):
        source(folder, name).sync(index, now)
        assert index.source_state(name)[FULL_SCAN_KEY] == now.isoformat()
    assert index.count_source("Local") == 2
    assert index.count_source("NAS") == 2

    # the primary folder's state is its own, and it does not reach the extra one
    assert {key for (_name, key) in index.state if _name == "Local"} >= {
        FOLDER_KEY + str(folders["primary"]),
        SETTINGS_KEY,
        FULL_SCAN_KEY,
    }

    # a photo removed from the primary folder leaves only the primary folder
    (folders["primary"] / "Martin" / "b.jpg").unlink()
    source(folders["primary"], "Local").sync(index, now + timedelta(minutes=1))
    assert index.count_source("Local") == 1
    assert index.count_source("NAS") == 2


def test_a_folder_needing_a_full_scan_is_listed_on_its_own(config, folders):
    sources = Sources(config, FakePlugins(), lambda: None)
    index = FakeIndex()
    assert sources.pending(index) == ["Local", "NAS"]  # both are new
    source(folders["primary"], "Local").sync(index)
    assert sources.pending(index) == ["NAS"]  # only the extra one is due


def test_an_unreadable_extra_folder_does_not_stop_the_others(folders, global_config):
    """A share that is not mounted must not empty the frame: the primary folder
    is still indexed, and the missing one keeps the photos already indexed."""
    global_config.set("use_local", "1")
    global_config.set("local_path", str(folders["primary"]))
    global_config.set("local_subfolders", "1")
    global_config.set("extra_local_paths", f"{folders['extra']}=NAS")
    index = FakeIndex()
    index.add_photos([photo(f"{folders['extra']}/Bartošovi/e.jpg", "NAS")])
    (folders["extra"] / "Bartošovi" / "c.jpg").unlink()
    (folders["extra"] / "Bartošovi").rmdir()
    (folders["extra"] / "Slovensko" / "d.jpg").unlink()
    (folders["extra"] / "Slovensko").rmdir()

    Sources(global_config, FakePlugins(), lambda: None).sync(index)
    assert index.count_source("NAS") == 1  # kept, not removed: it may come back
    assert index.count_source("Local") == 2


def test_a_single_missing_folder_is_still_an_error(tmp_path, global_config):
    """With one folder there is no other source to fall back on: its photos are
    gone from the screen, which the owner has to hear about."""
    folder = tmp_path / "photos"
    make_tree(folder, "Martin/b.jpg")
    global_config.set("use_local", "1")
    global_config.set("local_path", str(folder))
    global_config.set("local_subfolders", "1")
    global_config.set("extra_local_paths", "")
    index = FakeIndex()
    index.add_photos([photo(f"{folder}/Martin/b.jpg", "Local")])
    (folder / "Martin" / "b.jpg").unlink()
    (folder / "Martin").rmdir()
    with pytest.raises(UpdateError):
        Sources(global_config, FakePlugins(), lambda: None).sync(index)


def test_the_background_index_scans_every_folder(config):
    index = FakeIndex()
    Sources(config, FakePlugins(), lambda: None).index(index)
    assert index.count_source("Local") == 2
    assert index.count_source("NAS") == 2


# ------------------------------------------------------- events per source root


def test_a_photo_of_the_second_folder_derives_against_that_folder(config, folders):
    """The ordering plugin used to derive every local photo's event against the
    single ``local_path``; a photo of the extra folder is not below that root, so
    its whole path would have become its event."""
    rules = rules_from_config("", "path", "")
    roots = local_roots(config)
    assert roots == {"Local": str(folders["primary"]), "NAS": str(folders["extra"])}
    extra = photo(f"{folders['extra']}/Slovensko/d.jpg", "NAS")
    assert event_of(extra, rules, roots) == "Slovensko"
    groups, _by_id = group_by_event(
        [extra, photo(f"{folders['primary']}/Martin/b.jpg", "Local")], rules, roots
    )
    assert sorted(groups) == ["Martin", "Slovensko"]


def test_a_remote_photo_has_no_folder(config):
    """A Google Drive id is not a path; only the configured folders have a root.
    ``Drive`` is the engine's own name for that source -- and the one a local
    folder may not take (see above)."""
    roots = local_roots(config)
    assert root_of(roots, DRIVE_SOURCE) is None
    assert root_of(roots, LOCAL_SOURCE) == str(config.get("local_path"))


def test_the_captions_plugin_strips_the_root_of_any_local_folder(phrame_plugin, config, folders):
    """The caption's event is the path below the root of the folder the photo's
    source reads -- not only ``Local``, but every configured folder."""
    captions = phrame_plugin("phrame_captions")
    assert captions.event_id(photo(f"{folders['extra']}/Slovensko/d.jpg", "NAS")) == (
        "Slovensko/d.jpg"
    )
    assert captions.event_id(photo(f"{folders['primary']}/Martin/b.jpg", "Local")) == (
        "Martin/b.jpg"
    )
    assert captions.event_id(photo("file123", DRIVE_SOURCE)) == "file123"


def test_the_captions_plugin_reads_the_original_of_every_local_folder(
    phrame_plugin, config, folders
):
    """``is_local`` decides whether the caption reads the *original* for its EXIF
    date. A mounted folder's file is on disk; a Google Drive id is not -- it has
    to be downloaded first -- so only the configured folders count."""
    captions = phrame_plugin("phrame_captions")
    assert captions.is_local(photo(f"{folders['primary']}/Martin/b.jpg", "Local"))
    assert captions.is_local(photo(f"{folders['extra']}/Slovensko/d.jpg", "NAS"))
    assert not captions.is_local(photo("file123", DRIVE_SOURCE))


# --------------------------------------------------------- the progress display


def test_the_progress_query_needs_no_folder_name(tmp_path):
    """``PROGRESS_QUERY`` counted the folders of one *named* local source. It
    counts every folder being scanned now, without naming one, so the status bar
    works however many folders there are -- and the query still runs."""
    database = tmp_path / "photos.db"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(
            "CREATE TABLE source_state (source TEXT, key TEXT, value TEXT,"
            " PRIMARY KEY (source, key))"
        )
        connection.execute("CREATE TABLE listing (source TEXT, id TEXT, PRIMARY KEY (source, id))")
        for name in ("Local", "NAS"):
            for key, value in (
                ("scan:pass", "settings"),
                ("seen:/one", ""),
                ("folder:/one", "1"),
                ("scan:settings", "settings"),
            ):
                connection.execute("INSERT INTO source_state VALUES (?, ?, ?)", (name, key, value))
        connection.commit()
    assert indexing_text(str(database)) == "Local: 2 of about 2 folders"


def test_the_progress_is_quiet_without_an_index(tmp_path):
    assert indexing_text(str(tmp_path / "nope.db")) == ""
