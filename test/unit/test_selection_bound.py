"""The photo pick must not run away on slow storage (engine patch 0007).

A pick tries random rowids until one is a candidate, then falls back to a
random offset among the candidates (one statement — no ``ORDER BY random()``).
With sparse candidates — few unshown photos, a narrow filter, or the
pre-convert gate while the cache fills — the tries almost all miss, and every
try is a prepared statement with a real fixed cost: on the Zero W bench a pick
reached ~1900 statements and took seconds while the watcher converted in the
background. The probe budget is bounded so a pick stays a handful of
statements whatever the candidate density is. These tests run against the
engine from the ``vendor/epiframe`` submodule (the venv carries it; ``uv sync``
installs it from there).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from epiframe.photos import index as index_module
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


class CountingConnection:
    """Wraps the index connection and counts every statement run through it."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self.statements = 0

    def execute(self, sql: str, parameters: Any = ()) -> Any:
        self.statements += 1
        return self._connection.execute(sql, parameters)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)

    def __enter__(self) -> CountingConnection:
        return self

    def __exit__(self, *args: Any) -> None:
        pass


def build_index(
    tmp_path: Path, n_photos: int, converted: list[int], fingerprint: str = "fp1"
) -> Path:
    """An index of ``n_photos`` photos, ``converted`` of them recorded as
    converted under ``fingerprint``."""
    db = tmp_path / "photos.db"
    photos = [
        Photo(f"/photos/{i:04d}.jpg", "Local", TAKEN + timedelta(minutes=i))
        for i in range(n_photos)
    ]
    with PhotoIndex(db) as index:
        index.replace_source("Local", photos)
        for i in converted:
            index.set_conversion(photos[i], CONVERTED, fingerprint=fingerprint)
    return db


@NEEDS_NEW_SQLITE
def test_a_sparse_pick_stays_a_handful_of_statements(tmp_path: Path):
    # 5 converted candidates among 200 photos: the random rowids almost never
    # land on one, so the pick must fall through to the offset query quickly
    # instead of trying rowid after rowid
    db = build_index(tmp_path, n_photos=200, converted=[3, 47, 88, 120, 199])
    with PhotoIndex(db) as index:
        counter = CountingConnection(index._connection)
        index._connection = cast(sqlite3.Connection, counter)
        selection = Selection(converted_under="fp1")
        photo = index.random_photo(selection)
        assert photo is not None
        assert photo.id in {
            "/photos/0003.jpg",
            "/photos/0047.jpg",
            "/photos/0088.jpg",
            "/photos/0120.jpg",
            "/photos/0199.jpg",
        }
        # a bounded pick: the state reads of the last shown photo, the rowid
        # range, at most PROBES (8) tries and the offset pick - about 13, with
        # margin. The point is the absolute bound: at the old 64 tries this ran
        # ~69 statements, which is what made a photo change take seconds.
        assert counter.statements <= 20


@NEEDS_NEW_SQLITE
def test_a_dense_pick_hits_a_try_right_away(tmp_path: Path):
    # every photo a candidate: the first try lands on one (the fast path the
    # probes exist for — a 100k library with a full cache must not scan)
    db = build_index(tmp_path, n_photos=200, converted=list(range(200)))
    with PhotoIndex(db) as index:
        counter = CountingConnection(index._connection)
        index._connection = cast(sqlite3.Connection, counter)
        photo = index.random_photo(Selection(converted_under="fp1"))
        assert photo is not None
        assert counter.statements <= 6  # the state reads + the range + one try


@NEEDS_NEW_SQLITE
def test_the_probe_budget_stays_small():
    # the guard behind both tests above: the budget is what bounds a pick on
    # slow storage whatever the candidate density is (patch 0007: 64 tried
    # meant hundreds of statements per photo change while the cache filled)
    assert index_module.PROBES <= 16
