"""Opening an index an older phrame left behind (patches 0015 and 0022).

``CREATE TABLE IF NOT EXISTS`` never adds a column to a table that already
exists, and ``executescript`` aborts the whole script at its first error -- so a
single schema statement naming a column an existing table does not have stops
the index from opening *at all*, on every frame that indexed photos before that
column appeared. A fresh database carries every column and passes regardless,
so the only way to catch this is to open the schema an older phrame left behind.

That is what happened to ``signature`` (schema 7): its index was declared in
``SCHEMA`` while the column itself arrived a moment later in
``_migrate_columns()``. A frame whose index predated the column could not be
opened by the new code -- the slideshow kept showing the last photo while the
background indexer failed on every pass.
"""

from __future__ import annotations

import ast
import inspect
import re
import sqlite3
import textwrap
from pathlib import Path

import pytest
from epiframe.photos import index as index_module
from epiframe.photos.index import PhotoIndex

# The schema a phrame before patch 0022 left behind: schema 6, so ``event`` is
# in both the photo table and the staging one and ``signature`` is in neither.
SCHEMA_6 = """
CREATE TABLE photos (
    source TEXT NOT NULL, id TEXT NOT NULL, created TEXT NOT NULL,
    shown INTEGER NOT NULL DEFAULT 0, event TEXT, PRIMARY KEY (source, id)
);
CREATE INDEX photos_created ON photos (created);
CREATE INDEX photos_shown ON photos (shown);
CREATE INDEX photos_event_created ON photos (event, created);
CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE listing (
    source TEXT NOT NULL, id TEXT NOT NULL, created TEXT NOT NULL,
    event TEXT, PRIMARY KEY (source, id)
);
CREATE TABLE source_state (
    source TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (source, key)
);
CREATE TABLE broken (
    source TEXT NOT NULL, id TEXT NOT NULL, created TEXT NOT NULL,
    failures INTEGER NOT NULL, failed TEXT NOT NULL, PRIMARY KEY (source, id)
);
CREATE TABLE conversion_status (
    source TEXT NOT NULL, id TEXT NOT NULL, created TEXT NOT NULL,
    status TEXT NOT NULL, fingerprint TEXT, error TEXT, updated TEXT NOT NULL,
    PRIMARY KEY (source, id)
);
"""


def old_index(tmp_path: Path) -> Path:
    """An index as patch 0022's predecessor left it, with content in it."""
    path = tmp_path / "photos.db"
    connection = sqlite3.connect(path)
    try:
        connection.executescript(SCHEMA_6)
        connection.execute("PRAGMA user_version = 6")
        connection.executemany(
            "INSERT INTO photos (source, id, created, shown, event) VALUES (?, ?, ?, 0, ?)",
            [
                ("Local", "a.jpg", "2024-01-01T00:00:00", "Martin"),
                ("Local", "b.jpg", "2024-01-02T00:00:00", "Martin"),
                ("Drive", "c.jpg", "2024-01-03T00:00:00", None),
            ],
        )
        connection.execute(
            "INSERT INTO conversion_status (source, id, created, status, fingerprint,"
            " updated) VALUES ('Local', 'a.jpg', '2024-01-01T00:00:00', 'converted',"
            " 'fp', '2024-01-01T00:00:00')"
        )
        # scan state as an old frame leaves it: both sources last scanned in
        # full before the signature column existed
        connection.executemany(
            "INSERT INTO source_state (source, key, value) VALUES (?, ?, ?)",
            [
                ("Local", "scan:settings", "settings-6"),
                ("Local", "scan:full", "2024-01-01T00:00:00"),
                ("Drive", "scan:settings", "settings-6"),
                ("Drive", "scan:full", "2024-01-01T00:00:00"),
                ("Drive", "changes:token", "42"),
            ],
        )
        connection.commit()
    finally:
        connection.close()
    return path


@pytest.fixture
def opening(monkeypatch: pytest.MonkeyPatch):
    """``PhotoIndex`` refuses to open on a SQLite older than its own floor. This
    test is about the migration, not the version gate, so the gate steps aside
    and the migration runs on whatever SQLite the host happens to have -- a
    regression here must fail on a development host, not only on a frame."""
    monkeypatch.setattr(index_module, "check_sqlite_version", lambda: None)
    return PhotoIndex


def _read(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def test_an_index_that_predates_the_signature_column_opens(opening, tmp_path: Path) -> None:
    path = old_index(tmp_path)
    opening(path)  # the regression: this raised "no such column: signature"
    connection = _read(path)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == (
            index_module.SCHEMA_VERSION
        )
        for table in ("photos", "listing"):
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            assert "signature" in columns, f"{table} did not get the column"
        indexes = {row[1] for row in connection.execute("PRAGMA index_list(photos)")}
        assert "photos_signature" in indexes
        # the library and what is known about it survived the migration
        assert connection.execute("SELECT count(*) FROM photos").fetchone()[0] == 3
        assert connection.execute("SELECT count(*) FROM conversion_status").fetchone()[0] == 1
    finally:
        connection.close()


def test_the_migration_puts_every_source_due_for_a_full_scan(opening, tmp_path: Path) -> None:
    """Rows indexed before the signature column carry none, so no duplicate can
    be seen until each source is rescanned and the signatures filled in. The
    migration drops the full-scan markers so the background indexer rescans
    every source; the rest of the scan state survives."""
    path = old_index(tmp_path)
    opening(path)
    connection = _read(path)
    try:
        remaining = {
            row[0]: row[1]
            for row in connection.execute("SELECT source || '|' || key, value FROM source_state")
        }
    finally:
        connection.close()
    assert not [key for key in remaining if key.endswith("|scan:full")], (
        "a full scan is still not due; duplicates stay invisible until one runs"
    )
    assert remaining["Drive|changes:token"] == "42"
    assert remaining["Local|scan:settings"] == "settings-6"


def test_a_fresh_index_gets_the_signature_index_too(opening, tmp_path: Path) -> None:
    """The fix moves the index out of the schema script; a new frame must not
    lose it because of that."""
    path = tmp_path / "photos.db"
    opening(path)
    connection = _read(path)
    try:
        indexes = {row[1] for row in connection.execute("PRAGMA index_list(photos)")}
        assert "photos_signature" in indexes
    finally:
        connection.close()


def migrated_pairs() -> set[tuple[str, str]]:
    """The ``(table, column)`` pairs ``_migrate_columns`` adds, read from the
    code -- so the guard below keeps working for the next column too."""
    source = textwrap.dedent(inspect.getsource(PhotoIndex._migrate_columns))
    pairs: set[tuple[str, str]] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.For) or not isinstance(node.iter, ast.Tuple):
            continue
        for element in node.iter.elts:
            if isinstance(element, ast.Tuple) and len(element.elts) == 2:
                table, column = element.elts
                if isinstance(table, ast.Constant) and isinstance(column, ast.Constant):
                    pairs.add((str(table.value), str(column.value)))
    return pairs


def test_no_migrated_column_is_indexed_by_the_schema_script() -> None:
    """The invariant whose breach broke a frame: ``SCHEMA`` runs before the
    migration, so an index it declares on a column an existing table lacks
    aborts the script and the index never opens. Reading the migrated pairs from
    the code means this catches the same mistake for whatever column comes next,
    without anyone remembering to update a list here."""
    statements = re.findall(
        r"CREATE INDEX(?: IF NOT EXISTS)?\s+(\w+)\s+ON\s+(\w+)\s*\(([^)]*)\)",
        index_module.SCHEMA,
    )
    assert statements, "the schema script declares no indexes at all?"
    indexed = {
        (table, column.strip()) for _, table, columns in statements for column in columns.split(",")
    }
    overlap = indexed & migrated_pairs()
    assert not overlap, (
        f"SCHEMA indexes {sorted(overlap)} but those columns are added by "
        "_migrate_columns(); create the index there instead"
    )
