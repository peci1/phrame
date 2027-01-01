"""The pre-convert cache (engine patch 0005/0006) and the phrame_preconvert
watcher.

The cache is what makes photo switching trigger no computation: the watcher
converts every indexed photo ahead of time — the final display file, the
caption burned in, as a JPEG — records what it made of each one in the index
(``conversion_status``), and the service picks only the converted photos and
links their ready file into the display file — no fetch, no conversion, no
composition, ever. These tests cover the cache's atomicity (it must survive a
power cut in the middle of a conversion), the caption burn-in, the hard-link
install, the fingerprint (only what changes the file's bytes converts again:
the conversion settings, the burning plugins, ``RENDER_FORMAT`` — never the
engine version or the settings of plugins that do not burn), the conversion
records (converted / failed / not-yet-converted, a photo failure never retried,
a transient machine error deferred and retried) and
the watcher's sources and quota. They run against the engine from the
``vendor/epiframe`` submodule (the venv carries it; ``uv sync`` installs it
from there).
"""

from __future__ import annotations

import hashlib
import logging
import os
import signal
import sqlite3
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest
from epiframe.config import paths
from epiframe.config.manager import ConfigManager
from epiframe.photos.index import CONVERTED, FAILED, PhotoIndex, photo_time
from epiframe.photos.model import Photo, duplicate_signature
from epiframe.photos.selection import Selection, Sorting
from epiframe.plugins.manager import PluginManager
from epiframe.plugins.testing import check_plugin
from epiframe.processing.imagemagick import ConvertSettings, ImageMagick, Thumbnails
from epiframe.update import UpdateError, precache
from epiframe.update.flow import Mode, PhotoUpdate
from epiframe.update.times import StepTimes

from plugins.phrame_common.roots import local_roots
from plugins.phrame_preconvert import _plugin as plugin_module

TAKEN = datetime(2026, 7, 12, 14, 30)

# The engine's photo index needs SQLite 3.35+ (its own floor: "Bookworm or
# newer"); on an older host these tests skip instead of failing. CI's Python
# carries a modern SQLite, so they run there.
NEEDS_NEW_SQLITE = pytest.mark.skipif(
    sqlite3.sqlite_version_info < (3, 35, 0),
    reason="the photo index needs SQLite 3.35+ (the engine's floor)",
)

# These tests pass a fingerprint, so conversion() — the user of the conversion
# settings — never runs; lookups then need no plugin manager. The casts keep
# mypy happy about those unused slots.
NO_PLUGINS = cast(PluginManager, None)
SETTINGS = cast(ConvertSettings, MagicMock())


class FakeMagick(ImageMagick):
    """Stands in for ImageMagick: writes what ``convert`` would produce."""

    def __init__(self) -> None:
        super().__init__(binary="fake")

    def convert(
        self,
        source: str,
        target: str,
        settings: ConvertSettings,
        thumbnails: Thumbnails | None = None,
    ) -> None:
        Path(target).write_bytes(b"final")
        if thumbnails is not None:
            Path(thumbnails.original).write_bytes(b"original")
            Path(thumbnails.converted).write_bytes(b"converted")


class CountingMagick(FakeMagick):
    """FakeMagick that logs every conversion it was asked for to a file and
    fails the sources matching ``fail_on`` (a broken photo, an unreadable
    file).

    The log is a file, not an attribute: the conversion runs in a forked
    child whose copy of the instance diverges from the parent's -- the log is
    the evidence of what was (not) retried. ``fail_on`` is set by the parent
    before the fork, so the child sees it."""

    def __init__(self, fail_on: str = "", log: Path | None = None) -> None:
        super().__init__()
        self.fail_on = fail_on
        self.log = log

    def convert(
        self,
        source: str,
        target: str,
        settings: ConvertSettings,
        thumbnails: Thumbnails | None = None,
    ) -> None:
        if self.log is not None:
            with self.log.open("a") as handle:
                handle.write(f"{source}\n")
        if self.fail_on and self.fail_on in source:
            raise RuntimeError("no decode delegate for this image format")
        super().convert(source, target, settings, thumbnails)

    def logged(self) -> list[str]:
        """The sources this fake was asked to convert (empty when it never
        ran): the shared-state view of the forked children's calls."""
        if self.log is None or not self.log.exists():
            return []
        return self.log.read_text().splitlines()


class FlakyMagick(FakeMagick):
    """Fails with a memory error while a marker file exists and converts once
    it is removed: the machine runs out of memory for a while and recovers.

    The marker -- not an attribute -- carries the state: the conversion runs
    in a forked child whose copy of the instance (a failure counter included)
    diverges from the parent's; the parent drives the marker across passes."""

    def __init__(self, fail_on: str = "", marker: Path | None = None) -> None:
        super().__init__()
        self.fail_on = fail_on
        self.marker = marker

    def convert(
        self,
        source: str,
        target: str,
        settings: ConvertSettings,
        thumbnails: Thumbnails | None = None,
    ) -> None:
        if self.marker is not None and self.marker.exists():
            raise RuntimeError("[Errno 12] Cannot allocate memory: 'convert'")
        super().convert(source, target, settings, thumbnails)


class FakeCaptionPlugin:
    """Stands in for the phrame captions plugin: burns "the caption" in."""

    name = "fake caption"

    def postprocess_photo(self, photo_file) -> None:  # noqa: ANN001
        photo_file.path.write_bytes(b"captioned")


def a_photo(name: str = "IMG.jpg", source: str = "Local") -> Photo:
    return Photo(f"/photos/{name}", source, TAKEN)


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The cache in a temporary data directory."""
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    return precache.cache_dir()


def plugin_manager(directory: str = "/plugins") -> MagicMock:
    """A plugin manager stand-in: no plugins, no overlays, a real directory."""
    plugins = MagicMock()
    plugins.enabled.return_value = []
    plugins.with_hook.return_value = []
    plugins.source_of.return_value = None
    plugins.directory = Path(directory)
    return plugins


# ------------------------------------------------------------------- the cache


def test_tmp_keeps_the_extension():
    # ImageMagick reads the output format from the extension, so the temporary
    # name keeps it: .tmp goes before, not after
    assert precache._tmp(Path("/c/Local/fp/abc/final.jpg")) == Path("/c/Local/fp/abc/final.tmp.jpg")


def test_entry_gives_every_photo_a_folder_of_its_own(cache: Path, global_config: ConfigManager):
    found = precache.entry(global_config, "fp123", a_photo("IMG.jpg"))
    assert found.final.parent == found.thumb.parent == found.orig_thumb.parent
    assert found.final.name == "final.jpg"  # JPEGs whatever the display's names are
    assert found.final.parent.parent == cache / "Local" / "fp123"
    other = precache.entry(global_config, "fp123", a_photo("OTHER.jpg"))
    assert other.final.parent != found.final.parent


def test_find_is_none_until_converted(cache: Path, global_config: ConfigManager):
    assert precache.find(global_config, NO_PLUGINS, a_photo(), "fp123") is None


def test_convert_writes_and_find_sees_it(cache: Path, global_config: ConfigManager):
    source = Path("/photos/IMG.jpg")
    written = precache.convert(
        global_config, plugin_manager(), FakeMagick(), a_photo(), source, SETTINGS, "fp123"
    )
    assert written is True
    found = precache.find(global_config, NO_PLUGINS, a_photo(), "fp123")
    assert found is not None
    assert found.final.read_bytes() == b"final"
    assert found.thumb.read_bytes() == b"converted"
    assert found.orig_thumb.read_bytes() == b"original"
    # converting the same photo again is a no-op
    again = precache.convert(
        global_config, plugin_manager(), FakeMagick(), a_photo(), source, SETTINGS, "fp123"
    )
    assert again is False


def test_convert_burns_the_overlays_into_the_cache(
    cache: Path, tmp_path: Path, global_config: ConfigManager
):
    # the caption (the plugins' postprocess_photo) is part of the cached file:
    # showing the photo never composes it again
    plugins = plugin_manager()
    plugins.with_hook.side_effect = lambda hook: (
        [FakeCaptionPlugin()] if hook == "postprocess_photo" else []
    )
    plugins.directory = tmp_path
    precache.convert(
        global_config, plugins, FakeMagick(), a_photo(), Path("/photos/IMG.jpg"), SETTINGS, "fp1"
    )
    found = precache.find(global_config, plugins, a_photo(), "fp1")
    assert found is not None
    assert found.final.read_bytes() == b"captioned"


def test_convert_leaves_no_temporary_files(cache: Path, global_config: ConfigManager):
    precache.convert(
        global_config,
        plugin_manager(),
        FakeMagick(),
        a_photo(),
        Path("/photos/IMG.jpg"),
        SETTINGS,
        "fp123",
    )
    assert list(precache.cache_dir().glob(f"**/*{precache.TMP}*")) == []


def test_sweep_removes_leftover_temporary_files(cache: Path):
    # a conversion a power cut stopped leaves a .tmp file behind
    folder = cache / "Local" / "fp123" / "abc"
    folder.mkdir(parents=True)
    leftover = folder / "final.tmp.jpg"
    leftover.write_bytes(b"partial")
    assert precache.sweep() == 1
    assert not leftover.exists()


def test_check_layout_wipes_an_older_cache(cache: Path):
    old = cache / "Local" / "fp1" / "abc"
    old.mkdir(parents=True)
    (old / "clean.bmp").write_bytes(b"layout 1")
    precache.check_layout()
    assert not (cache / "Local").exists()
    assert (cache / "LAYOUT").read_text(encoding="utf-8") == precache.LAYOUT


def test_check_layout_does_not_rewrite_a_current_marker(cache: Path):
    # the plugin checks every pass: a current marker must not be rewritten (SD wear)
    precache.check_layout()
    marker = cache / "LAYOUT"
    before = marker.stat().st_mtime_ns
    precache.check_layout()
    assert marker.stat().st_mtime_ns == before


# ------------------------------------------------------------------ the install


def test_install_links_the_cached_file(tmp_path: Path):
    source = tmp_path / "final.jpg"
    source.write_bytes(b"jpeg")
    target = tmp_path / "display" / "photo.jpg"
    precache.install(source, target)
    assert target.read_bytes() == b"jpeg"
    assert target.stat().st_ino == source.stat().st_ino  # the same file: no copy
    assert target.parent.is_dir()


def test_install_replaces_the_old_file(tmp_path: Path):
    source = tmp_path / "final.jpg"
    source.write_bytes(b"new")
    target = tmp_path / "photo.jpg"
    target.write_bytes(b"old")
    precache.install(source, target)
    assert target.read_bytes() == b"new"


def test_install_copies_across_file_systems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # the display folder on another file system (e.g. a RAM disk): a copy
    def no_link(src: str, dst: str, **kwargs: object) -> None:
        raise OSError("cross-device link")

    monkeypatch.setattr(os, "link", no_link)
    source = tmp_path / "final.jpg"
    source.write_bytes(b"jpeg")
    target = tmp_path / "photo.jpg"
    precache.install(source, target)
    assert target.read_bytes() == b"jpeg"
    assert target.stat().st_ino != source.stat().st_ino


# ----------------------------------------------------------------- fingerprint


def test_fingerprint_is_stable_and_follows_the_settings(
    global_config: ConfigManager, tmp_path: Path
):
    plugins = plugin_manager(directory=str(tmp_path))
    _settings, first = precache.conversion(global_config, plugins)
    _settings, again = precache.conversion(global_config, plugins)
    assert first == again  # stable: the cache survives restarts
    global_config.set("image_width", "801")
    _settings, changed = precache.conversion(global_config, plugins)
    assert changed != first  # a conversion change converts again


def test_fingerprint_follows_the_caption_settings(
    phrame_plugin, global_config: ConfigManager, tmp_path: Path
):
    # the caption is burned into the cache: a caption change converts again
    captions = phrame_plugin("phrame_captions")
    plugins = plugin_manager(directory=str(tmp_path))
    plugins.with_hook.return_value = [captions]
    _settings, first = precache.conversion(global_config, plugins)
    captions.config.set("font_size", "30")
    _settings, changed = precache.conversion(global_config, plugins)
    assert changed != first


def test_fingerprint_ignores_the_plugins_that_do_not_burn(
    phrame_plugin, global_config: ConfigManager, tmp_path: Path
):
    # the ordering plugin's settings (the window, the batch size) cannot change
    # the file: tuning them must not reconver the cache — that was the flaw
    # behind the wasted reconversion on the bench (a storage setting joined the
    # hash and invalidated all 1397 entries)
    ordering = phrame_plugin("phrame_ordering")
    plugins = plugin_manager(directory=str(tmp_path))
    plugins.with_hook.return_value = []  # nothing burns into the file
    _settings, first = precache.conversion(global_config, plugins)
    ordering.config.set("window", "128")
    ordering.config.set("batch_fast", "12")
    assert ordering.config.getint("window") == 128  # the setting really took
    _settings, changed = precache.conversion(global_config, plugins)
    assert changed == first


def test_fingerprint_ignores_the_engine_version(
    global_config: ConfigManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # a plain app update must not reconver the cache: the engine version is
    # not part of the fingerprint (ADR 0016). The version is not read at all
    # any more — this pins that contract: re-adding it fails here
    import epiframe.version as version_module

    plugins = plugin_manager(directory=str(tmp_path))
    _settings, first = precache.conversion(global_config, plugins)
    monkeypatch.setattr(version_module, "__version__", "9.9.9-rc1")
    _settings, after = precache.conversion(global_config, plugins)
    assert after == first


def test_fingerprint_follows_the_render_format(
    global_config: ConfigManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # RENDER_FORMAT is the manually bumpable part: a release that changes the
    # rendered bytes without a settings change bumps it and the frames reconver
    # exactly once, on that release
    plugins = plugin_manager(directory=str(tmp_path))
    _settings, first = precache.conversion(global_config, plugins)
    assert first  # the default RENDER_FORMAT is part of the hash
    monkeypatch.setattr(precache, "RENDER_FORMAT", "99")  # any value != the default
    _settings, bumped = precache.conversion(global_config, plugins)
    assert bumped != first


# ------------------------------------------------------------- the update flow


class FakeDrive:
    """Stands in for :class:`DriveSource`: downloads what convert would read.

    The download lands in the cache's work folder under a name of the watcher's
    choosing, which is what makes two concurrent conversions of different photos
    (or of the same one) stop deleting each other's file.
    """

    def download(self, photo: Photo, folder: str, name: str) -> SimpleNamespace:
        path = Path(folder) / name
        path.write_bytes(b"jpg")
        return SimpleNamespace(path=path)


def make_index(tmp_path: Path, photo: Photo) -> Path:
    db = tmp_path / "photos.db"
    with PhotoIndex(db) as index:
        index.replace_source(photo.source, [photo])
    _age_local(photo)
    return db


def _age_local(photo: Photo) -> None:
    """A local file written just now is "still being copied" and the pass
    defers it (the copy-stability check); age it so the pass under test
    converts it -- a test about the deferral sets the mtime itself."""
    if photo.source != "Local":
        return
    try:
        old = time.time() - 300
        os.utime(photo.id, (old, old))
    except OSError:
        pass


@NEEDS_NEW_SQLITE
def test_prepare_installs_a_cached_photo(
    global_config: ConfigManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    local = tmp_path / "photos" / "a.jpg"
    local.parent.mkdir()
    local.write_bytes(b"jpg")
    photo = Photo(str(local), "Local", TAKEN)
    db = make_index(tmp_path, photo)
    global_config.set("photo_db_file", str(db))
    global_config.set("photo_convert_path", str(tmp_path / "convert"))
    (tmp_path / "convert").mkdir()
    plugins = plugin_manager(directory=str(tmp_path))
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    with PhotoIndex(db) as index:
        # the conversion is computed here, exactly as the lookup below computes it
        precache.convert(global_config, plugins, FakeMagick(), photo, local)
    pipeline = MagicMock()
    update = PhotoUpdate(global_config, plugins, pipeline, Mode.SHOW)
    with PhotoIndex(db) as index:
        update._prepare(index, Selection(), StepTimes())
    pipeline.install.assert_called_once()  # the cache branch: no fetch, no conversion
    entry = pipeline.install.call_args[0][0]
    assert entry.final.is_file()
    pipeline.prepare.assert_not_called()


@NEEDS_NEW_SQLITE
def test_prepare_skips_a_photo_whose_entry_is_missing(
    global_config: ConfigManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # showing a photo never converts it: a photo the cache does not have ready
    # is skipped — never fetched and converted on the spot — and the error
    # says how far the watcher got
    local = tmp_path / "photos" / "a.jpg"
    local.parent.mkdir()
    local.write_bytes(b"jpg")
    photo = Photo(str(local), "Local", TAKEN)
    db = make_index(tmp_path, photo)
    global_config.set("photo_db_file", str(db))
    global_config.set("photo_convert_path", str(tmp_path / "convert"))
    (tmp_path / "convert").mkdir()
    plugins = plugin_manager(directory=str(tmp_path))
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    pipeline = MagicMock()
    update = PhotoUpdate(global_config, plugins, pipeline, Mode.SHOW)
    with PhotoIndex(db) as index, pytest.raises(UpdateError) as error:
        update._prepare(index, Selection(), StepTimes())
    pipeline.install.assert_not_called()
    message = str(error.value)
    assert "1 indexed" in message
    assert "0 pre-converted" in message
    assert "1 not yet converted" in message


@NEEDS_NEW_SQLITE
def test_prepare_picks_only_converted_photos(
    global_config: ConfigManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # the gated selection (what the update builds from the conversion status)
    # picks the converted photo only: the not-yet-converted one is never tried
    good = tmp_path / "photos" / "good.jpg"
    bad = tmp_path / "photos" / "bad.jpg"
    good.parent.mkdir()
    good.write_bytes(b"jpg")
    bad.write_bytes(b"jpg")
    good_photo = Photo(str(good), "Local", TAKEN)
    bad_photo = Photo(str(bad), "Local", TAKEN)
    db = tmp_path / "photos.db"
    with PhotoIndex(db) as index:
        index.replace_source("Local", [good_photo, bad_photo])
    global_config.set("photo_db_file", str(db))
    global_config.set("photo_convert_path", str(tmp_path / "convert"))
    (tmp_path / "convert").mkdir()
    plugins = plugin_manager(directory=str(tmp_path))
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    _settings, fingerprint = precache.conversion(global_config, plugins)
    with PhotoIndex(db) as index:
        precache.convert(global_config, plugins, FakeMagick(), good_photo, good)
        index.set_conversion(good_photo, CONVERTED, fingerprint=fingerprint)
    pipeline = MagicMock()
    update = PhotoUpdate(global_config, plugins, pipeline, Mode.SHOW)
    gated = replace(Selection(), converted_under=fingerprint)
    with PhotoIndex(db) as index:
        update._prepare(index, gated, StepTimes())
    pipeline.install.assert_called_once()
    entry = pipeline.install.call_args[0][0]
    # the installed entry is the converted photo's, not the other one's
    digest = hashlib.sha256(str(good).encode("utf-8", "replace")).hexdigest()[:40]
    assert entry.final.parent.name == digest


# --------------------------------------------------- the conversion records


def make_index_of(tmp_path: Path, *photos: Photo) -> Path:
    db = tmp_path / "photos.db"
    with PhotoIndex(db) as index:
        for source in {photo.source for photo in photos}:
            index.replace_source(source, [photo for photo in photos if photo.source == source])
    for photo in photos:
        _age_local(photo)
    return db


@NEEDS_NEW_SQLITE
def test_the_gate_offers_only_converted_photos(tmp_path: Path):
    # the selection the update builds is filtered by the records: only the
    # photos converted under the current conversion can be picked — showing a
    # photo never converts it
    a = Photo("/photos/a.jpg", "Local", TAKEN)
    b = Photo("/photos/b.jpg", "Local", TAKEN)
    db = make_index_of(tmp_path, a, b)
    with PhotoIndex(db) as index:
        index.set_conversion(a, CONVERTED, fingerprint="fp1")
        index.set_conversion(b, FAILED, error="ImageMagickError: boom")
        assert index.count() == 2  # everything is indexed ...
        gated = replace(Selection(), converted_under="fp1")
        assert index.count(gated) == 1  # ... but only the converted one is shown
        assert index.random_photo(gated) == a
        assert index.count(replace(Selection(), converted_under="fp2")) == 0
        assert index.random_photo(replace(Selection(), converted_under="fp2")) is None


@NEEDS_NEW_SQLITE
def test_the_records_follow_a_changed_photo(tmp_path: Path):
    # a record refers to the photo's time: a changed file is not-yet-converted
    # again (and a failure is retried for the new file)
    a = Photo("/photos/a.jpg", "Local", TAKEN)
    db = make_index_of(tmp_path, a)
    with PhotoIndex(db) as index:
        index.set_conversion(a, CONVERTED, fingerprint="fp1")
        gated = replace(Selection(), converted_under="fp1")
        assert index.count(gated) == 1
        index.add_photos([Photo("/photos/a.jpg", "Local", TAKEN + timedelta(days=1))])
        assert index.count(gated) == 0  # the file changed: convert it again


@NEEDS_NEW_SQLITE
def test_the_gate_composes_with_dates_and_limit(tmp_path: Path):
    # the date filter and the limit apply to the converted photos
    photos = [Photo(f"/photos/{i}.jpg", "Local", TAKEN + timedelta(days=i)) for i in range(3)]
    db = make_index_of(tmp_path, *photos)
    with PhotoIndex(db) as index:
        for photo in photos:
            index.set_conversion(photo, CONVERTED, fingerprint="fp1")
        gated = replace(
            Selection(),
            converted_under="fp1",
            after=TAKEN,  # strictly after: the day-1 and day-2 photos
            limit=1,
        )
        assert index.count(gated) == 1
        assert index.random_photo(gated) == photos[1]


@NEEDS_NEW_SQLITE
def test_next_photo_walks_only_the_converted_photos(tmp_path: Path):
    # sequential mode: next_photo follows the converted photos, in order
    photos = [Photo(f"/photos/{i}.jpg", "Local", TAKEN + timedelta(days=i)) for i in range(3)]
    a, b, c = photos
    db = make_index_of(tmp_path, *photos)
    with PhotoIndex(db) as index:
        index.set_conversion(b, CONVERTED, fingerprint="fp1")
        index.set_conversion(c, CONVERTED, fingerprint="fp1")
        gated = replace(Selection(), converted_under="fp1", sorting=Sorting.NONE)
        assert index.next_photo(gated) == b  # a is not a candidate
        index.mark_shown(b, gated)
        assert index.next_photo(gated, after=b) == c
        index.mark_shown(c, gated)
        assert index.next_photo(gated, after=c) == b  # the cycle starts over


@NEEDS_NEW_SQLITE
def test_counts_and_prune(tmp_path: Path):
    # the counts behind the "nothing is ready" error; the records of the photos
    # gone from the index do not accumulate
    a, b, c = (Photo(f"/photos/{i}.jpg", "Local", TAKEN) for i in range(3))
    db = make_index_of(tmp_path, a, b, c)
    with PhotoIndex(db) as index:
        index.set_conversion(a, CONVERTED, fingerprint="fp1")
        index.set_conversion(b, FAILED, error="boom")
        assert index.conversion_counts() == {
            "total": 3,
            "converted": 1,
            "failed": 1,
            "not_yet": 1,
        }
        index.remove_photos("Local", [a.id])
        index.prune_conversion()
        statuses = index.conversion_statuses()
        assert (a.source, a.id) not in statuses
        assert (b.source, b.id) in statuses
        assert index.conversion_counts() == {
            "total": 2,
            "converted": 0,
            "failed": 1,
            "not_yet": 1,
        }


# --------------------------------------------------------------- the watcher


def make_frame(global_config: ConfigManager, tmp_path: Path) -> MagicMock:
    frame = MagicMock()
    frame.config = global_config
    frame.plugins = plugin_manager(directory=str(tmp_path))
    frame.busy = False
    return frame


@NEEDS_NEW_SQLITE
def test_pass_converts_indexed_photos(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    local = tmp_path / "photos" / "a.jpg"
    local.parent.mkdir()
    local.write_bytes(b"jpg")
    db = make_index(tmp_path, Photo(str(local), "Local", TAKEN))
    global_config.set("photo_db_file", str(db))
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: FakeMagick())
    frame = make_frame(global_config, tmp_path)
    plugin._pass(frame, threading.Event())
    finals = list(precache.cache_dir().glob("*/*/*/final.jpg"))
    assert len(finals) == 1
    assert finals[0].read_bytes() == b"final"
    assert local.read_bytes() == b"jpg"  # the local file is left alone
    # a second pass converts nothing again
    plugin._pass(frame, threading.Event())
    assert len(list(precache.cache_dir().glob("*/*/*/final.jpg"))) == 1


@NEEDS_NEW_SQLITE
def test_pass_logs_a_line_for_every_converted_photo(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    # a pass over a backlog is otherwise silent until its summary at the end,
    # which a full cache refill may not reach for an hour: every converted
    # file logs its own line (observed on the frame -- the journal showed
    # nothing while the watcher converted the Mamka backlog)
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    local = tmp_path / "photos" / "a.jpg"
    local.parent.mkdir()
    local.write_bytes(b"jpg")
    db = make_index(tmp_path, Photo(str(local), "Local", TAKEN))
    global_config.set("photo_db_file", str(db))
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: FakeMagick())
    frame = make_frame(global_config, tmp_path)
    with caplog.at_level(logging.INFO, logger="epiframe"):
        plugin._pass(frame, threading.Event())
    lines = [r.getMessage() for r in caplog.records if "Pre-converted" in r.getMessage()]
    assert any(str(local) in line for line in lines)
    # and not again on the second pass, which converts nothing
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="epiframe"):
        plugin._pass(frame, threading.Event())
    assert not [r for r in caplog.records if "Pre-converted" in r.getMessage()]


def test_the_standalone_runner_logs_under_the_epiframe_tree():
    # setup_logging configures the "epiframe" logger only; a logger outside
    # that tree drops its INFO lines (the runner's startup message once never
    # reached the journal) -- it must log through get_logger
    import inspect

    from plugins.phrame_preconvert import __main__ as runner

    source = inspect.getsource(runner)
    assert 'logging.getLogger("phrame_preconvert")' not in source
    assert "get_logger(" in source


@NEEDS_NEW_SQLITE
def test_a_photo_shared_two_ways_is_converted_once(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """The watcher works on the deduplicated set, not the raw index.

    A family shares a folder two ways (a local folder and the cloud one), so the
    index holds both copies; converting both would spend the Zero W's CPU and
    the cache quota on one picture -- and the slideshow would then pick only one
    of them, so the other's conversion would be for nothing.
    """
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    local = tmp_path / "photos" / "a.jpg"
    local.parent.mkdir()
    local.write_bytes(b"jpg")
    signature = duplicate_signature("a.jpg", 3)
    shared = [
        Photo(str(local), "Local", TAKEN, signature=signature),
        Photo("drive-id", "Drive", TAKEN, signature=signature),
    ]
    db = make_index_of(tmp_path, *shared)
    global_config.set("photo_db_file", str(db))
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: FakeMagick())
    # "Drive" sorts before "Local", so the cloud copy is the one shown -- and the
    # only one converted (the watcher downloads it into its own work file)
    monkeypatch.setattr(plugin_module, "drive_source", lambda config: FakeDrive())
    frame = make_frame(global_config, tmp_path)
    plugin._pass(frame, threading.Event())

    with PhotoIndex(db) as index:
        statuses = index.conversion_statuses()
    # one of the two copies is converted -- the one the slideshow would pick
    assert len(statuses) == 1
    assert len(list(precache.cache_dir().glob("*/*/*/final.jpg"))) == 1


@NEEDS_NEW_SQLITE
def test_pass_records_converted_and_failed_photos(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # what the watcher makes of every photo is recorded in the index:
    # converted (under which conversion) or failed (why)
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    good = tmp_path / "photos" / "good.jpg"
    bad = tmp_path / "photos" / "bad.jpg"
    good.parent.mkdir()
    good.write_bytes(b"jpg")
    bad.write_bytes(b"jpg")
    good_photo = Photo(str(good), "Local", TAKEN)
    bad_photo = Photo(str(bad), "Local", TAKEN)
    db = make_index_of(tmp_path, good_photo, bad_photo)
    global_config.set("photo_db_file", str(db))
    magick = CountingMagick(fail_on="bad", log=tmp_path / "calls.txt")
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: magick)
    frame = make_frame(global_config, tmp_path)
    plugin._pass(frame, threading.Event())
    _settings, fingerprint = precache.conversion(global_config, frame.plugins)
    with PhotoIndex(db) as index:
        statuses = index.conversion_statuses()
        ok = statuses[("Local", str(good))]
        assert ok.status == CONVERTED
        assert ok.fingerprint == fingerprint
        assert ok.created == photo_time(good_photo)
        failed = statuses[("Local", str(bad))]
        assert failed.status == FAILED
        assert failed.error and "no decode delegate" in failed.error
    # a failed photo is not retried; the converted one is not converted again
    plugin._pass(frame, threading.Event())
    assert len(magick.logged()) == 2  # one call each, nothing retried


def test_the_plugin_loads_without_ctypes(monkeypatch: pytest.MonkeyPatch):
    # a CPython built without the libffi headers has no _ctypes extension
    # (the bench's 3.11 was built that way); the plugin must still load --
    # the conversions simply run without the eager heap trim
    import ctypes as real_ctypes  # captured before it gets blocked below
    import importlib

    import plugins.phrame_preconvert._plugin as module

    # None in sys.modules makes ``import ctypes`` raise ImportError
    monkeypatch.setitem(sys.modules, "ctypes", None)
    try:
        reloaded = importlib.reload(module)
        assert reloaded.ctypes is None
        assert reloaded._malloc_trim is None
    finally:
        monkeypatch.setitem(sys.modules, "ctypes", real_ctypes)
        importlib.reload(module)  # the real module back for the other tests


@pytest.mark.parametrize(
    "error",
    [
        # what the bench's OOM loop recorded, verbatim: the machine ran out of
        # memory, the photos are healthy -- these must stay retryable
        "ImageMagickError: [Errno 12] Cannot allocate memory: '/home/pi/opt/phrame/im/bin/convert'",
        "ImageMagickError: convert: Insufficient memory (case 4)"
        " `/home/pi/apps/phrame-v2/data/preconvert/Local/fp/x/final.tmp.jpg`"
        " @ error/jpeg.c/JPEGErrorHandler/339.",
        "ImageMagickError: convert: exit code -11",
        "ImageMagickError: /home/pi/opt/phrame/im/bin/convert: error while"
        " loading shared libraries: libz.so.1: failed to map segment from"
        " shared object",
        # what a service restart recorded, verbatim: systemd SIGTERMs the whole
        # cgroup, ImageMagick exits with status 15 and an empty stderr -- the
        # photo is healthy (it converts fine once the service is back up)
        "ImageMagickError: convert: exit code 15",
        # a bare exit code with no decoder diagnostics is always an outside
        # kill, whatever the number (the OOM killer's -9, a segfault's -11)
        "ImageMagickError: convert: exit code -9",
        "ImageMagickError: convert: exit code 137",
        # what the frame recorded, verbatim: a healthy photo that simply needed
        # longer than ImageMagick's own limit while the cache was refilling on a
        # loaded Zero W -- and was then excluded for good
        "RuntimeError: ImageMagickError: Command '['/usr/bin/convert', '-define',"
        " 'jpeg:size=1024x600', '/home/pi/photos-orig/Peckovi/Mallorca/SAM_2136.JPG[0]',"
        " ... ]' timed out after 600 seconds",
    ],
)
def test_the_machine_fault_errors_are_transient(error: str):
    assert plugin_module._transient(RuntimeError(error))


def test_a_missing_path_in_our_own_cache_is_a_machine_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The frame's eleven Drive failures, verbatim: the downloaded original was
    gone by the time convert opened it. The folder is ours, so the photo is not
    at fault -- while the same message naming the *photo's* folder still is."""
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    cache = precache.cache_dir()
    ours = (
        "RuntimeError: ImageMagickError: convert: unable to open image"
        f" '{cache}/.work/preconvert.jpg': Adresář nebo soubor neexistuje"
        " @ error/blob.c/OpenBlob/3723."
    )
    assert plugin_module._transient(RuntimeError(ours))
    theirs = (
        "RuntimeError: ImageMagickError: convert: unable to open image"
        f" '{tmp_path}/photos/a.jpg': No such file or directory"
    )
    assert not plugin_module._transient(RuntimeError(theirs))


def test_the_download_name_keeps_the_photos_and_the_processes_apart():
    """The downloads share one folder, so a fixed name lets one conversion
    delete the file another is reading (the frame's Drive failures)."""
    first = plugin_module._work_name(Photo("1AbCdEf", "Drive", TAKEN))
    second = plugin_module._work_name(Photo("1AbCdEf2", "Drive", TAKEN))
    assert first != second
    assert f"{os.getpid()}-" in first  # and in this process only
    # a photo id with anything odd in it is still one usable file name
    odd = plugin_module._work_name(Photo("a b/c\\d..e", "Drive", TAKEN))
    assert odd and not {" ", "/", "\\", ".."} & set(odd.split(os.sep))
    assert "/" not in odd and "\\" not in odd


@pytest.mark.parametrize(
    "error",
    [
        # facts about the photo: recorded as failed, never retried
        "ImageMagickError: no decode delegate for this image format",
        "ImageMagickError: unable to open image `x.jpg': No such file or directory",
        "ImageMagickError: convert: improper image header `x.jpg'",
        "FileNotFoundError: [Errno 2] No such file or directory: '/photos/x.jpg'",
    ],
)
def test_a_broken_photo_stays_a_permanent_failure(error: str):
    assert not plugin_module._transient(RuntimeError(error))


@NEEDS_NEW_SQLITE
def test_pass_defers_a_transient_machine_error_and_retries_it(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # an error of the machine under pressure is not a fact about the photo:
    # nothing is recorded, the photo stays not-yet-converted, and the next
    # pass retries it -- once the memory is back it converts like any other
    # photo (the bench's OOM loop recorded 968 healthy photos as failed)
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    local = tmp_path / "photos" / "img.jpg"
    local.parent.mkdir()
    local.write_bytes(b"jpg")
    db = make_index(tmp_path, Photo(str(local), "Local", TAKEN))
    global_config.set("photo_db_file", str(db))
    pressure = tmp_path / "pressure"  # the machine is under pressure ...
    pressure.touch()
    magick = FlakyMagick(fail_on="img", marker=pressure)
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: magick)
    frame = make_frame(global_config, tmp_path)
    plugin._pass(frame, threading.Event())
    with PhotoIndex(db) as index:
        assert ("Local", str(local)) not in index.conversion_statuses()  # deferred
    assert not list(precache.cache_dir().glob("*/*/*/final.jpg"))
    # the machine recovered (the marker is gone): the next pass converts the
    # photo and records it -- the deferred-then-converted sequence is the
    # evidence that the error was not a fact about the photo
    pressure.unlink()
    plugin._pass(frame, threading.Event())
    with PhotoIndex(db) as index:
        assert index.conversion_statuses()[("Local", str(local))].status == CONVERTED
    assert len(list(precache.cache_dir().glob("*/*/*/final.jpg"))) == 1


@NEEDS_NEW_SQLITE
def test_a_hung_conversion_child_is_killed_and_deferred(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # a conversion that never finishes must not keep the watcher thread: the
    # child is killed after CHILD_TIMEOUT, nothing is recorded and the photo
    # stays not-yet-converted (a machine fault, retried on a later pass)
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    local = tmp_path / "photos" / "a.jpg"
    local.parent.mkdir()
    local.write_bytes(b"jpg")
    db = make_index(tmp_path, Photo(str(local), "Local", TAKEN))
    global_config.set("photo_db_file", str(db))
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: FakeMagick())
    monkeypatch.setattr(plugin_module, "CHILD_TIMEOUT", 0.3)

    def never_returns(*args, **kwargs):
        time.sleep(30)
        return True

    monkeypatch.setattr(precache, "convert", never_returns)
    frame = make_frame(global_config, tmp_path)
    started = time.monotonic()
    plugin._pass(frame, threading.Event())
    assert time.monotonic() - started < 10  # the watcher is not stuck on the child
    with PhotoIndex(db) as index:
        assert ("Local", str(local)) not in index.conversion_statuses()
    assert list(precache.cache_dir().glob("*/*/*/final.jpg")) == []


@NEEDS_NEW_SQLITE
def test_a_crashed_conversion_child_is_a_machine_fault(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # a child that dies without reporting (what an OOM kill looks like) is a
    # machine fault: nothing is recorded, the photo is retried on a later pass
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    local = tmp_path / "photos" / "a.jpg"
    local.parent.mkdir()
    local.write_bytes(b"jpg")
    db = make_index(tmp_path, Photo(str(local), "Local", TAKEN))
    global_config.set("photo_db_file", str(db))
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: FakeMagick())

    def crashes(*args, **kwargs):
        os.kill(os.getpid(), signal.SIGKILL)

    monkeypatch.setattr(precache, "convert", crashes)
    frame = make_frame(global_config, tmp_path)
    plugin._pass(frame, threading.Event())
    with PhotoIndex(db) as index:
        assert ("Local", str(local)) not in index.conversion_statuses()
    assert list(precache.cache_dir().glob("*/*/*/final.jpg")) == []


@NEEDS_NEW_SQLITE
def test_pass_retries_a_failed_photo_after_its_file_changes(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # the record refers to the photo's time: a changed file is a new state, a
    # failure does not block it forever
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    bad = tmp_path / "photos" / "bad.jpg"
    bad.parent.mkdir()
    bad.write_bytes(b"jpg")
    photo = Photo(str(bad), "Local", TAKEN)
    db = make_index(tmp_path, photo)
    global_config.set("photo_db_file", str(db))
    magick = CountingMagick(fail_on="bad", log=tmp_path / "calls.txt")
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: magick)
    frame = make_frame(global_config, tmp_path)
    plugin._pass(frame, threading.Event())
    with PhotoIndex(db) as index:
        assert index.conversion_statuses()[("Local", str(bad))].status == FAILED
    # the file changed (a new time) and is readable now: it converts again
    magick.fail_on = ""
    changed = Photo(str(bad), "Local", TAKEN + timedelta(hours=1))
    with PhotoIndex(db) as index:
        index.add_photos([changed])
    plugin._pass(frame, threading.Event())
    with PhotoIndex(db) as index:
        status = index.conversion_statuses()["Local", str(bad)]
        assert status.status == CONVERTED
        assert status.created == photo_time(changed)
    assert len(magick.logged()) == 2  # tried once per file state, not more


@NEEDS_NEW_SQLITE
def test_pass_backfills_a_cache_made_before_the_records(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # entries without a record (a cache filled before the records existed): the
    # first pass records them, it does not convert them again
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    local = tmp_path / "photos" / "a.jpg"
    local.parent.mkdir()
    local.write_bytes(b"jpg")
    photo = Photo(str(local), "Local", TAKEN)
    db = make_index(tmp_path, photo)
    global_config.set("photo_db_file", str(db))
    frame = make_frame(global_config, tmp_path)
    precache.check_layout()  # mark the cache: the pass must not wipe the entry
    with PhotoIndex(db) as index:
        precache.convert(global_config, frame.plugins, FakeMagick(), photo, local)
        # no record: the entry predates them
    magick = CountingMagick(log=tmp_path / "calls.txt")
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: magick)
    plugin._pass(frame, threading.Event())
    assert magick.logged() == []  # recorded, not converted again
    _settings, fingerprint = precache.conversion(global_config, frame.plugins)
    with PhotoIndex(db) as index:
        status = index.conversion_statuses()[("Local", str(local))]
        assert status.status == CONVERTED
        assert status.fingerprint == fingerprint


@NEEDS_NEW_SQLITE
def test_pass_reconverts_under_a_new_conversion(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # a changed conversion (the caption settings, the panel size): every photo
    # converts again and the record follows the new fingerprint
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    local = tmp_path / "photos" / "a.jpg"
    local.parent.mkdir()
    local.write_bytes(b"jpg")
    photo = Photo(str(local), "Local", TAKEN)
    db = make_index(tmp_path, photo)
    global_config.set("photo_db_file", str(db))
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: FakeMagick())
    frame = make_frame(global_config, tmp_path)
    plugin._pass(frame, threading.Event())
    _settings, first = precache.conversion(global_config, frame.plugins)
    captions = phrame_plugin("phrame_captions")  # its settings join the fingerprint
    frame.plugins.with_hook.return_value = [captions]
    plugin._pass(frame, threading.Event())
    _settings, fingerprint = precache.conversion(global_config, frame.plugins)
    assert fingerprint != first  # the caption change really changed the conversion
    finals = list(precache.cache_dir().glob("*/*/*/final.jpg"))
    assert len(finals) == 1  # the old conversion's folder was removed (ADR 0016)
    assert finals[0].parts[-3] == fingerprint  # the photo converted again under the new one
    with PhotoIndex(db) as index:
        status = index.conversion_statuses()[("Local", str(local))]
        assert status.status == CONVERTED
        assert status.fingerprint == fingerprint


@NEEDS_NEW_SQLITE
def test_pass_removes_the_cache_of_an_old_conversion(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # the fingerprint changed (a setting that changes the file, a bumped
    # RENDER_FORMAT): the entries of the previous conversion can never be shown
    # again, so the pass removes their folders — they only eat the quota
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    local = tmp_path / "photos" / "a.jpg"
    local.parent.mkdir()
    local.write_bytes(b"jpg")
    photo = Photo(str(local), "Local", TAKEN)
    db = make_index(tmp_path, photo)
    global_config.set("photo_db_file", str(db))
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: FakeMagick())
    frame = make_frame(global_config, tmp_path)
    plugin._pass(frame, threading.Event())
    old = precache.conversion(global_config, frame.plugins)[1]
    assert (precache.cache_dir() / "Local" / old).is_dir()
    # a bump of the manually bumpable part: the watcher converts under the new
    # fingerprint and the old folder goes with it
    monkeypatch.setattr(precache, "RENDER_FORMAT", "99")  # any value != the default
    plugin._pass(frame, threading.Event())
    new = precache.conversion(global_config, frame.plugins)[1]
    assert new != old
    assert not (precache.cache_dir() / "Local" / old).exists()
    assert (precache.cache_dir() / "Local" / new).is_dir()
    with PhotoIndex(db) as index:
        status = index.conversion_statuses()[("Local", str(local))]
        assert status.status == CONVERTED
        assert status.fingerprint == new


@NEEDS_NEW_SQLITE
def test_pass_converts_nothing_when_the_cache_is_at_its_quota(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # at the quota, converting would only evict: the photos stay
    # not-yet-converted and a recorded photo whose file is gone stops being
    # offered; raising the quota lets the conversion go on
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    a = tmp_path / "photos" / "a.jpg"
    b = tmp_path / "photos" / "b.jpg"
    a.parent.mkdir()
    a.write_bytes(b"jpg")
    b.write_bytes(b"jpg")
    photo_a = Photo(str(a), "Local", TAKEN)
    photo_b = Photo(str(b), "Local", TAKEN + timedelta(hours=1))
    db = make_index_of(tmp_path, photo_a, photo_b)
    global_config.set("photo_db_file", str(db))
    frame = make_frame(global_config, tmp_path)
    _settings, fingerprint = precache.conversion(global_config, frame.plugins)
    # a: recorded as converted, its file gone (evicted); the cache is full
    with PhotoIndex(db) as index:
        index.set_conversion(photo_a, CONVERTED, fingerprint=fingerprint)
    precache.check_layout()  # mark the cache: the pass must not wipe the filler
    # the filler sits under the current fingerprint: entries of other
    # fingerprints are removed by the pass (they can never be shown again)
    make_cache_folder(precache.cache_dir(), fingerprint, "filler", 1024 * 1024, 900)
    plugin.config.set("quota_mb", "1")
    magick = CountingMagick(log=tmp_path / "calls.txt")
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: magick)
    plugin._pass(frame, threading.Event())
    assert magick.logged() == []  # no room: nothing converts
    with PhotoIndex(db) as index:
        statuses = index.conversion_statuses()
        assert ("Local", str(a)) not in statuses  # evicted: not offered anymore
        assert ("Local", str(b)) not in statuses  # not-yet-converted
    # the quota grows: the conversion goes on
    plugin.config.set("quota_mb", "10")
    plugin._pass(frame, threading.Event())
    assert len(magick.logged()) == 2
    with PhotoIndex(db) as index:
        statuses = index.conversion_statuses()
        assert statuses[("Local", str(a))].status == CONVERTED
        assert statuses[("Local", str(b))].status == CONVERTED


@NEEDS_NEW_SQLITE
def test_pass_converts_a_read_only_source_without_writing_to_it(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    # the local photo folder — and an SMB share mounted into it — is
    # read-only: the watcher converts copies into the cache and never writes
    # to the source (no file, no new file, no touched mtime).
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    folder = tmp_path / "photos"
    folder.mkdir()
    local = folder / "a.jpg"
    local.write_bytes(b"jpg")
    local.chmod(0o444)
    folder.chmod(0o555)
    db = make_index(tmp_path, Photo(str(local), "Local", TAKEN))
    mtime = local.stat().st_mtime_ns  # after the age set by make_index
    global_config.set("photo_db_file", str(db))
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: FakeMagick())
    frame = make_frame(global_config, tmp_path)
    try:
        plugin._pass(frame, threading.Event())
    finally:
        folder.chmod(0o755)  # let pytest clean tmp_path up
    assert len(list(precache.cache_dir().glob("*/*/*/final.jpg"))) == 1
    assert local.read_bytes() == b"jpg"
    assert local.stat().st_mtime_ns == mtime
    assert [entry.name for entry in folder.iterdir()] == ["a.jpg"]  # nothing added


@NEEDS_NEW_SQLITE
def test_pass_downloads_drive_photos_and_removes_them(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    db = make_index(tmp_path, Photo("drive-id-1", "Drive", TAKEN))
    global_config.set("photo_db_file", str(db))
    downloaded: list[Path] = []

    class FakeDrive:
        def download(self, photo, directory, name):  # noqa: ANN001, ANN202
            path = Path(directory) / f"{name}.jpg"
            path.write_bytes(b"jpg")
            downloaded.append(path)
            return SimpleNamespace(path=path, description="")

    monkeypatch.setattr(plugin_module, "drive_source", lambda config: FakeDrive())
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: FakeMagick())
    frame = make_frame(global_config, tmp_path)
    plugin._pass(frame, threading.Event())
    assert len(list(precache.cache_dir().glob("Drive/*/*/final.jpg"))) == 1
    assert downloaded and not downloaded[0].exists()  # the download is removed


@NEEDS_NEW_SQLITE
def test_pass_uses_a_plugin_sources_fetch_hook(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    db = make_index(tmp_path, Photo("remote-1", "plugin:other", TAKEN))
    global_config.set("photo_db_file", str(db))
    fetched: list[Path] = []

    source_plugin = MagicMock()
    source_plugin.implements.return_value = True

    def fetch(photo, directory, name):  # noqa: ANN001, ANN202
        path = Path(directory) / f"{name}.jpg"
        path.write_bytes(b"jpg")
        fetched.append(path)
        return path

    source_plugin.fetch_photo.side_effect = fetch
    frame = make_frame(global_config, tmp_path)
    frame.plugins.source_of.return_value = source_plugin
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: FakeMagick())
    plugin._pass(frame, threading.Event())
    assert len(list(precache.cache_dir().glob("plugin:other/*/*/final.jpg"))) == 1
    assert fetched and not fetched[0].exists()


@NEEDS_NEW_SQLITE
def test_pass_yields_to_a_stopping_service(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    local = tmp_path / "photos" / "a.jpg"
    local.parent.mkdir()
    local.write_bytes(b"jpg")
    db = make_index(tmp_path, Photo(str(local), "Local", TAKEN))
    global_config.set("photo_db_file", str(db))
    monkeypatch.setattr(plugin_module, "ImageMagick", lambda *a, **k: FakeMagick())
    frame = make_frame(global_config, tmp_path)
    stop = threading.Event()
    stop.set()  # the service is stopping: the pass must not convert
    plugin._pass(frame, stop)
    assert list(precache.cache_dir().glob("*/*/*/final.jpg")) == []


@NEEDS_NEW_SQLITE
def test_pass_wipes_a_cache_of_an_older_layout(
    phrame_plugin,
    global_config: ConfigManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    plugin = phrame_plugin("phrame_preconvert")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    old = precache.cache_dir() / "Local" / "fp1" / "abc"
    old.mkdir(parents=True)
    (old / "clean.bmp").write_bytes(b"layout 1")
    db = make_index(tmp_path, Photo(str(tmp_path / "gone.jpg"), "Local", TAKEN))
    global_config.set("photo_db_file", str(db))
    frame = make_frame(global_config, tmp_path)
    plugin._pass(frame, threading.Event())  # the photo is gone: nothing converts
    assert not (precache.cache_dir() / "Local").exists()  # the old cache went


def test_plugin_passes_the_engine_kit_checks(phrame_plugin):
    check_plugin(phrame_plugin("phrame_preconvert"))


# --------------------------------------------------------------------- quota


def make_cache_folder(cache: Path, fingerprint: str, name: str, size: int, mtime: float) -> Path:
    folder = cache / "Local" / fingerprint / name
    folder.mkdir(parents=True)
    (folder / "final.jpg").write_bytes(b"x" * size)
    os.utime(folder / "final.jpg", (mtime, mtime))
    return folder


def test_quota_evicts_the_oldest_photos(phrame_plugin, cache: Path):
    plugin = phrame_plugin("phrame_preconvert")
    half_mb = 500 * 1024
    make_cache_folder(cache, "fp", "aaa", half_mb, 1000)
    make_cache_folder(cache, "fp", "bbb", half_mb, 1001)
    make_cache_folder(cache, "fp", "ccc", half_mb, 1002)
    plugin.config.set("quota_mb", "1")  # 1.5 MB in, 1 MB allowed
    evicted = plugin._enforce_quota()
    assert evicted == {cache / "Local" / "fp" / "aaa"}  # the oldest went ...
    assert not (cache / "Local" / "fp" / "aaa").exists()
    assert (cache / "Local" / "fp" / "bbb").exists()
    assert (cache / "Local" / "fp" / "ccc").exists()


@NEEDS_NEW_SQLITE
def test_clear_evicted_forgets_the_records(
    phrame_plugin, global_config: ConfigManager, tmp_path: Path
):
    # an evicted photo is not-yet-converted again: its record goes with the
    # file, so the engine stops offering it (a photo change must not skip a
    # photo whose converted file is not there)
    plugin = phrame_plugin("phrame_preconvert")
    a = Photo("/photos/a.jpg", "Local", TAKEN)
    other = Photo("/photos/other.jpg", "Local", TAKEN)
    db = make_index_of(tmp_path, a, other)
    global_config.set("photo_db_file", str(db))
    plugins = plugin_manager(directory=str(tmp_path))
    _settings, fingerprint = precache.conversion(global_config, plugins)
    with PhotoIndex(db) as index:
        index.set_conversion(a, CONVERTED, fingerprint=fingerprint)
        index.set_conversion(other, CONVERTED, fingerprint=fingerprint)
        folder = precache.entry(global_config, fingerprint, a).final.parent
        plugin._clear_evicted(index, global_config, fingerprint, [a, other], {folder})
        statuses = index.conversion_statuses()
        assert (a.source, a.id) not in statuses  # the evicted one went ...
        assert (other.source, other.id) in statuses  # ... the others stayed


def test_quota_of_zero_means_no_limit(phrame_plugin, cache: Path):
    plugin = phrame_plugin("phrame_preconvert")
    folder = make_cache_folder(cache, "fp", "aaa", 2 * 1024 * 1024, 1000)
    plugin.config.set("quota_mb", "0")
    plugin._enforce_quota()
    assert folder.exists()


def test_half_copied_local_photo_is_deferred(phrame_plugin, tmp_path: Path):
    # the family uploads the originals into the folder: a half-written file
    # must not be converted (ImageMagick tolerates a truncated JPEG and fills
    # the rest with gray, and the record would say "converted"). Such a photo
    # is picked up on a later pass, once the copy settled
    plugin = phrame_plugin("phrame_preconvert")
    local = tmp_path / "a.jpg"
    local.write_bytes(b"jpg")
    os.utime(local, (time.time() - 300, time.time() - 300))
    roots = {"Local": str(tmp_path)}
    assert plugin._stable(Photo(str(local), "Local", TAKEN), roots)
    os.utime(local, None)  # just copied
    assert not plugin._stable(Photo(str(local), "Local", TAKEN), roots)
    # remote sources are downloaded, never copied in place: always stable
    assert plugin._stable(Photo("remote-id", "Drive", TAKEN), roots)


def test_a_photo_of_an_extra_folder_waits_for_its_copy(
    phrame_plugin, global_config: ConfigManager, tmp_path: Path
):
    """An SMB share is read in place exactly like the primary folder, so a
    half-written file on a NAS must not be cached as final. The guard used to
    compare the source *name* with ``Local``, which let every folder of
    ``extra_local_paths`` through -- and a share the family copies onto is
    copied onto file by file, the same as the folder it came from."""
    plugin = phrame_plugin("phrame_preconvert")
    share = tmp_path / "nas"
    share.mkdir()
    global_config.set("local_path", str(tmp_path / "primary"))
    global_config.set("extra_local_paths", f"{share}=NAS")
    roots = local_roots(global_config)
    copied = share / "c.jpg"
    copied.write_bytes(b"jpg")
    assert not plugin._stable(Photo(str(copied), "NAS", TAKEN), roots)
    os.utime(copied, (time.time() - 300, time.time() - 300))  # the copy settled
    assert plugin._stable(Photo(str(copied), "NAS", TAKEN), roots)
    # Drive is downloaded into the work directory: nothing is copied in place
    assert plugin._stable(Photo("remote-id", "Drive", TAKEN), roots)


# ------------------------------------------------- the watcher on its own


def test_service_thread_returns_when_in_service_is_off(
    phrame_plugin, global_config: ConfigManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # a deployment that runs the watcher as its own service
    # (phrame-preconvert.service) turns the plugin's thread off: the engine
    # must not convert the photos as well
    plugin = phrame_plugin("phrame_preconvert")
    plugin.config.set("in_service", "0")
    runs: list[tuple[object, object]] = []
    monkeypatch.setattr(plugin, "run", lambda host, stop: runs.append((host, stop)))
    plugin.service_thread(make_frame(global_config, tmp_path), threading.Event())
    assert runs == []


def test_service_thread_runs_the_watcher_by_default(
    phrame_plugin, global_config: ConfigManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    plugin = phrame_plugin("phrame_preconvert")
    assert plugin.config.getint("in_service") == 1  # the committed default
    runs: list[tuple[object, object]] = []
    monkeypatch.setattr(plugin, "run", lambda host, stop: runs.append((host, stop)))
    frame = make_frame(global_config, tmp_path)
    stop = threading.Event()
    plugin.service_thread(frame, stop)
    assert runs == [(frame, stop)]


def test_run_passes_until_stopped(
    phrame_plugin, global_config: ConfigManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # the loop extracted from service_thread: one pass now, then stop
    plugin = phrame_plugin("phrame_preconvert")
    passes: list[object] = []

    def one_pass(host: object, stop_event: threading.Event) -> None:
        passes.append(host)
        stop_event.set()

    monkeypatch.setattr(plugin, "_pass", one_pass)
    frame = make_frame(global_config, tmp_path)
    plugin.run(frame, threading.Event())
    assert passes == [frame]


def test_standalone_host_busy_follows_the_pid_file(
    global_config: ConfigManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # the standalone watcher cannot see the service's in-process state: it
    # yields while a photo change (epiframe prepare) holds the PID file
    from plugins.phrame_preconvert import __main__ as runner

    seen: list[str] = []

    def running(path: object) -> bool:
        seen.append(str(path))
        return True

    monkeypatch.setattr(runner, "holder_runs", running)
    global_config.set("pid_file", "/run/phrame-test.pid")
    host = runner.StandaloneHost(global_config, plugin_manager(directory=str(tmp_path)))
    assert host.busy
    assert seen == ["/run/phrame-test.pid"]
    monkeypatch.setattr(runner, "holder_runs", lambda path: False)
    assert not host.busy
