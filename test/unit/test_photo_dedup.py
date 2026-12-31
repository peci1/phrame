"""The same photo reached through two sources is shown once.

A family shares a folder two ways -- it sits on the frame's disk *and* in a cloud
folder -- and the frame must not show every picture twice. Each source indexes
its own copy (they are separate sources, and one disappearing must not lose the
other), so the deduplication happens where the two meet: in the candidates the
slideshow draws from.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import pytest
from epiframe.photos.index import PhotoIndex
from epiframe.photos.model import Photo, duplicate_signature
from epiframe.photos.selection import Selection

TAKEN = datetime(2024, 5, 1, 12, 0, 0)


def photo(path: str, source: str, name: str, size: int, minute: int = 0) -> Photo:
    """A photo as a source reports it: signed by the file name and size."""
    return Photo(
        path,
        source,
        TAKEN.replace(minute=minute),
        signature=duplicate_signature(name, size),
    )


@pytest.fixture
def index(tmp_path: Path):
    """An index that skips itself when the host's SQLite is too old.

    The engine needs SQLite 3.35+ (the frame's Trixie has 3.46); the development
    host may not, and the index tests must not fail there -- they run on the Pi.
    """
    if sqlite3.sqlite_version_info < (3, 35, 0):
        pytest.skip("the photo index needs SQLite 3.35+ (the engine's floor)")
    with PhotoIndex(tmp_path / "photos.db") as photo_index:
        yield photo_index


def test_the_same_photo_in_two_sources_is_shown_once(index) -> None:
    """The acceptance case: one file, two sources, one photo on screen."""
    index.replace_source("Local", [photo("/home/pi/photos/a.jpg", "Local", "a.jpg", 1000)])
    index.replace_source("Drive", [photo("drive-id-1", "Drive", "a.jpg", 1000)])

    ids = [(row.source, row.id) for row in index.candidates(Selection())]
    # "Drive" sorts before "Local", so the cloud copy is the one shown -- and
    # only it is shown
    assert ids == [("Drive", "drive-id-1")]


def test_the_survivor_is_the_first_source_in_name_order(index) -> None:
    """Stable across re-synchronisations and reboots: whichever source synced
    last does not decide, so the photo does not start jumping between the two."""
    index.replace_source("Zebra", [photo("z", "Zebra", "a.jpg", 1000)])
    index.replace_source("Alpha", [photo("a", "Alpha", "a.jpg", 1000)])
    shown = {row.source for row in index.candidates(Selection())}
    assert shown == {"Alpha"}

    # ... and re-syncing the other source does not take it over
    index.replace_source("Zebra", [photo("z", "Zebra", "a.jpg", 1000)])
    shown = {row.source for row in index.candidates(Selection())}
    assert shown == {"Alpha"}


def test_different_photos_are_all_shown(index) -> None:
    """Only identical content is folded away."""
    index.replace_source(
        "Local",
        [
            photo("/p/a.jpg", "Local", "a.jpg", 1000),
            photo("/p/b.jpg", "Local", "b.jpg", 2000),
        ],
    )
    index.replace_source("Drive", [photo("d1", "Drive", "a.jpg", 1000)])
    shown = sorted(row.id for row in index.candidates(Selection()))
    assert shown == ["/p/b.jpg", "d1"]


def test_a_different_size_is_a_different_photo(index) -> None:
    """The same file name with a different size is a different picture (a
    re-export, a thumbnail), not a duplicate."""
    index.replace_source("Local", [photo("/p/a.jpg", "Local", "a.jpg", 1000)])
    index.replace_source("Drive", [photo("d1", "Drive", "a.jpg", 999)])
    assert len(list(index.candidates(Selection()))) == 2


def test_a_photo_without_a_signature_is_never_a_duplicate(index) -> None:
    """A source that cannot say what identifies its photos (a plugin source
    that sets no signature) must still be shown rather than silently dropped."""
    index.replace_source("Local", [Photo("/p/a.jpg", "Local", TAKEN)])
    index.replace_source("Drive", [Photo("d1", "Drive", TAKEN)])
    assert len(list(index.candidates(Selection()))) == 2


def test_both_copies_stay_indexed(index) -> None:
    """The deduplication is about *showing*, not about the index: each source
    keeps its own copy, so removing one source does not lose the other."""
    index.replace_source("Local", [photo("/p/a.jpg", "Local", "a.jpg", 1000)])
    index.replace_source("Drive", [photo("d1", "Drive", "a.jpg", 1000)])
    assert index.count_source("Local") == 1
    assert index.count_source("Drive") == 1

    index.remove_photos("Drive", ["d1"])
    shown = [row.id for row in index.candidates(Selection())]
    assert shown == ["/p/a.jpg"]


def test_a_signature_is_kept_across_a_re_sync(index) -> None:
    """A re-sync of an unchanged photo must not blank its signature (the same
    reason a re-sync must not blank the event a plugin derived)."""
    index.replace_source("Local", [photo("/p/a.jpg", "Local", "a.jpg", 1000)])
    index.replace_source("Local", [photo("/p/a.jpg", "Local", "a.jpg", 1000)])
    (stored,) = index._connection.execute(  # noqa: SLF001 - the column is not public
        "SELECT signature FROM photos WHERE source = 'Local'"
    ).fetchall()
    assert stored[0] == duplicate_signature("a.jpg", 1000)


def test_the_signature_is_stored_and_read_back(index) -> None:
    index.replace_source("Local", [photo("/p/a.jpg", "Local", "a.jpg", 1000)])
    (row,) = index.candidates(Selection())
    assert row.signature == duplicate_signature("a.jpg", 1000)


def test_the_pre_convert_gate_deduplicates_too(index) -> None:
    """The slideshow's real query joins the conversion records; the dedup has to
    hold there as well, or a duplicate would be drawn once the cache fills."""
    local = photo("/p/a.jpg", "Local", "a.jpg", 1000)
    drive = photo("d1", "Drive", "a.jpg", 1000)
    index.replace_source("Local", [local])
    index.replace_source("Drive", [drive])
    for listed in (local, drive):
        index.set_conversion(listed, "converted", "fingerprint")
    shown = [row.id for row in index.candidates(Selection(converted_under="fingerprint"))]
    assert len(shown) == 1


def test_the_local_source_signs_its_photos(tmp_path: Path) -> None:
    """End to end from the file system: a scan reports a signature built from
    the file's own name and size, which is what a cloud listing reports too."""
    from epiframe.sources.local import LocalSource

    folder = tmp_path / "photos"
    folder.mkdir()
    content = b"\xff\xd8\xff\xd9" + b"x" * 996  # 1000 bytes
    (folder / "a.jpg").write_bytes(content)

    # the engine's extensions carry no leading dot
    source = LocalSource(str(folder), recursive=False, extensions=("jpg",))
    (listed,) = list(source.photos())
    assert listed.signature == duplicate_signature("a.jpg", len(content))


def test_the_drive_source_signs_its_files() -> None:
    """The cloud side of the same contract: a Drive listing names and sizes the
    file, and signs it the same way."""
    from epiframe.sources.drive import DriveFile

    file = DriveFile.from_json(
        {"id": "d1", "name": "a.jpg", "mimeType": "image/jpeg", "size": "1000"}
    )
    assert file.signature() == duplicate_signature("a.jpg", 1000)
    # a listing without a size (an old cached one) still produces a signature,
    # just a weaker one -- never a crash
    unsigned = DriveFile.from_json({"id": "d1", "name": "a.jpg"})
    assert unsigned.signature() == duplicate_signature("a.jpg", 0)
