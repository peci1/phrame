"""A photo change must never wait on Google Drive (engine patch 0012).

``epiframe prepare`` runs as a fresh process on every photo change. With Drive
enabled it used to construct the Drive source right there — importing
``google.auth`` and ``cryptography`` (seconds of CPU on a Zero W) — and read
the Drive Changes API over the network, so next/prev waited on Drive on every
press even though the background indexing is what actually syncs Drive. Now
the photo change reads nothing from Drive (a due full listing *and* a due
changes read are both left to the background indexing) and the Drive session
is built lazily, on the first real API call. These tests run against the
engine from the ``vendor/epiframe`` submodule (the venv carries it; ``uv sync``
installs it from there).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from epiframe.core.media_types import EXTENSIONS
from epiframe.photos.index import PhotoIndex
from epiframe.sources.drive import (
    DRIVE_SOURCE,
    FOLDER_KEY,
    FOLDER_TYPE,
    Change,
    ChangePage,
    DriveClient,
    DriveFile,
    DriveSource,
)

TAKEN = "2024:05:01 10:00:00"
ROOT = "root-folder-0001"
NOW = datetime(2026, 7, 12, 14, 30)

# The engine's photo index needs SQLite 3.35+ (its own floor); on an older
# host these tests skip instead of failing.
NEEDS_NEW_SQLITE = pytest.mark.skipif(
    sqlite3.sqlite_version_info < (3, 35, 0),
    reason="the photo index needs SQLite 3.35+ (the engine's floor)",
)


def folder(file_id: str = ROOT) -> DriveFile:
    return DriveFile(file_id, file_id, FOLDER_TYPE)


def photo(file_id: str, parent: str = ROOT) -> DriveFile:
    return DriveFile(file_id, f"{file_id}.jpg", "image/jpeg", parents=(parent,), taken=TAKEN)


class RecordingDrive:
    """A minimal in-memory Drive that counts the API calls the source makes."""

    def __init__(self) -> None:
        self.account = "frame@project.iam.gserviceaccount.com"
        self.files: dict[str, DriveFile] = {}
        self.log: list[Change] = []
        self.children_calls = 0
        self.changes_calls = 0

    def add(self, *files: DriveFile) -> None:
        for file in files:
            self.files[file.id] = file
            self.log.append(Change(file.id, file))

    def file(self, file_id: str, fields: str) -> dict[str, Any]:
        file = self.files[file_id]
        return {"name": file.name, "mimeType": file.mime_type, "trashed": file.trashed}

    def children(self, folder_ids: Sequence[str]) -> Iterator[DriveFile]:
        self.children_calls += 1
        return iter(
            sorted(
                (f for f in self.files.values() if set(f.parents) & set(folder_ids)),
                key=lambda f: f.name,
            )
        )

    def start_page_token(self) -> str:
        return str(len(self.log))

    def changes(self, token: str) -> Iterator[ChangePage]:
        self.changes_calls += 1
        yield ChangePage(self.log[int(token) :], str(len(self.log)))

    def download(self, file_id: str, destination: Path) -> Path:
        destination.write_bytes(file_id.encode())
        return destination


def make_source(drive: RecordingDrive, **kwargs: Any) -> DriveSource:
    return DriveSource(drive, [ROOT], True, EXTENSIONS, **kwargs)


@NEEDS_NEW_SQLITE
def test_a_photo_change_reads_nothing_from_drive(tmp_path: Path) -> None:
    drive = RecordingDrive()
    drive.add(folder(), photo("p1"))
    src = make_source(drive)
    with PhotoIndex(tmp_path / "photos.db") as index:
        src.sync(index, now=NOW)  # the background full listing
        assert index.count_source(DRIVE_SOURCE) == 1

        drive.children_calls = drive.changes_calls = 0
        drive.add(photo("p2"))  # a new photo lands on Drive

        result = src.sync(index, now=NOW, full_scans=False)  # a photo change

        assert drive.changes_calls == 0  # no Changes API read ...
        assert drive.children_calls == 0  # ... and no listing
        assert result.changes == 0
        assert index.count_source(DRIVE_SOURCE) == 1  # p2 waits for the indexer


@NEEDS_NEW_SQLITE
def test_a_changes_read_is_rate_limited(tmp_path: Path) -> None:
    drive = RecordingDrive()
    drive.add(folder(), photo("p1"))
    src = make_source(drive, changes_interval=timedelta(minutes=5))
    with PhotoIndex(tmp_path / "photos.db") as index:
        src.sync(index, now=NOW)  # the full listing
        src.sync(index, now=NOW)  # the first (due) changes read sets the marker

        state = index.source_state(DRIVE_SOURCE)
        assert src.changes_pending(state, NOW) is False
        assert src.changes_pending(state, NOW + timedelta(minutes=4)) is False
        assert src.changes_pending(state, NOW + timedelta(minutes=5)) is True


@NEEDS_NEW_SQLITE
def test_the_background_indexing_picks_up_a_new_photo(tmp_path: Path) -> None:
    drive = RecordingDrive()
    drive.add(folder(), photo("p1"))
    src = make_source(drive)
    with PhotoIndex(tmp_path / "photos.db") as index:
        src.sync(index, now=NOW)
        drive.add(photo("p2"))

        result = src.sync(index, now=NOW)  # the background indexing (full scans)

        assert result.changes == 1
        assert index.count_source(DRIVE_SOURCE) == 2


def test_from_key_file_defers_the_session(tmp_path: Path) -> None:
    key = tmp_path / "drive_key.json"
    key.write_text(json.dumps({"type": "service_account", "client_email": "frame@example.com"}))
    client = DriveClient.from_key_file(str(key))
    assert client.account == "frame@example.com"
    # The session — and with it the google.auth / cryptography import — is
    # built on the first API call, not here: a photo change never pays for it.
    assert client._session is None


@NEEDS_NEW_SQLITE
def test_a_full_listing_records_the_folder_path_of_every_photo(tmp_path: Path) -> None:
    """A Drive photo's id is an opaque cloud id, so the source records each
    photo's folder path -- relative to the configured root -- while it lists;
    the ``sync_events`` hook derives the event from it (engine patch 0028). The
    tree's folder paths are recorded too, so a photo that arrives between
    listings can be placed as well."""
    drive = RecordingDrive()
    drive.add(
        folder(),  # the configured root
        DriveFile("sub-folder-1", "Izrael", FOLDER_TYPE, parents=(ROOT,)),
        photo("p1", parent="sub-folder-1"),  # root/Izrael/p1.jpg
        photo("p2"),  # root/p2.jpg -- directly in the root
    )
    src = make_source(drive)
    with PhotoIndex(tmp_path / "photos.db") as index:
        src.sync(index, now=NOW)
        assert index.photo_paths(DRIVE_SOURCE) == {"p1": "Izrael/p1.jpg", "p2": "p2.jpg"}
        state = index.source_state(DRIVE_SOURCE)
        assert state[FOLDER_KEY + "sub-folder-1"] == "Izrael"
        assert state[FOLDER_KEY + ROOT] == ""


@NEEDS_NEW_SQLITE
def test_a_photo_that_arrives_between_listings_gets_its_path(tmp_path: Path) -> None:
    """A photo added to Drive after the listing arrives through the Changes API,
    which never lists it; its path is built from the recorded path of its folder
    so the hook can still derive its event (engine patch 0028)."""
    drive = RecordingDrive()
    drive.add(folder(), DriveFile("sub-folder-1", "Izrael", FOLDER_TYPE, parents=(ROOT,)))
    src = make_source(drive)
    with PhotoIndex(tmp_path / "photos.db") as index:
        src.sync(index, now=NOW)  # the full listing records the tree's folder paths
        drive.add(photo("p3", parent="sub-folder-1"))
        src.sync(index, now=NOW)  # the changes read picks the new photo up
        assert index.count_source(DRIVE_SOURCE) == 1
        assert index.photo_paths(DRIVE_SOURCE) == {"p3": "Izrael/p3.jpg"}


@NEEDS_NEW_SQLITE
def test_a_removed_photo_loses_its_recorded_path(tmp_path: Path) -> None:
    """A photo deleted from Drive is removed with its recorded path, so a later
    full listing does not leave a stale ``path:`` entry behind (engine patch
    0028)."""
    drive = RecordingDrive()
    drive.add(folder(), photo("p1"))
    src = make_source(drive)
    with PhotoIndex(tmp_path / "photos.db") as index:
        src.sync(index, now=NOW)
        assert index.photo_paths(DRIVE_SOURCE) == {"p1": "p1.jpg"}
        # the photo is removed on Drive: the changes read reports it as gone
        drive.files.pop("p1")
        drive.log.append(Change("p1", None))
        src.sync(index, now=NOW)
        assert index.count_source(DRIVE_SOURCE) == 0
        assert index.photo_paths(DRIVE_SOURCE) == {}
