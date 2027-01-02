"""The Sources tab: what the frame has indexed, and showing one event alone.

Two halves, because the feature crosses two processes:

* :class:`~webui.phrame_webui.sources.Sources` reads the engine's photo index
  read-only and turns a focus request into a file;
* the ordering policy walks the focused event chronologically and reports when
  it ran out, so the plugin can end the visit and carry on with the library.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from epiframe.photos.model import Photo

from plugins.phrame_common.exclusions import read_excluded
from plugins.phrame_common.focus import UNNAMED_LABEL, EventFocus, read_focus, write_focus
from plugins.phrame_ordering.policy import EventBatchPolicy, PolicyConfig, group_by_event
from test.fixtures.make_library import NOW

# The engine's photo table as the dedup signature column makes it (patch 0022).
# Built here rather than through PhotoIndex because that needs SQLite 3.35+,
# which the test host may not have; the schema-shape test below catches the two
# drifting apart.
SCHEMA = """
CREATE TABLE photos (
    source TEXT NOT NULL,
    id TEXT NOT NULL,
    created TEXT NOT NULL,
    shown INTEGER NOT NULL DEFAULT 0,
    event TEXT,
    signature TEXT,
    PRIMARY KEY (source, id)
);
"""

# (source, id, created, event, signature). No two rows share a signature here,
# so every row is a kept copy and the counts are the plain ones; the dedup test
# below adds the duplicate case.
ROWS = [
    ("Local", "/home/pi/photos-orig/Martin/a.jpg", "2021-05-02T10:00:00", "Martin", None),
    ("Local", "/home/pi/photos-orig/Martin/b.jpg", "2021-05-03T10:00:00", "Martin", None),
    ("Local", "/home/pi/photos-orig/Jitka/c.jpg", "2020-12-31T23:00:00", "Jitka", None),
    # a photo whose folder gives no event: it groups under the empty name
    ("Local", "/home/pi/photos-orig/loose.jpg", "2022-01-01T09:00:00", None, None),
    # the Drive source, whose ids carry no folders at all
    ("Drive", "1AbCdEf", "2019-07-08T09:00:00", None, None),
]


@pytest.fixture
def index(tmp_path):
    path = tmp_path / "photos.db"
    with sqlite3.connect(path) as connection:
        connection.executescript(SCHEMA)
        connection.executemany(
            "INSERT INTO photos (source, id, created, shown, event, signature)"
            " VALUES (?, ?, ?, 0, ?, ?)",
            ROWS,
        )
    return path


def test_the_index_really_has_the_event_column() -> None:
    """The tab reads ``photos.event``; if the engine's table stops having it the
    tab must fail loudly here rather than show an empty library on a frame."""
    from epiframe.photos.index import SCHEMA as ENGINE_SCHEMA

    assert "event TEXT" in ENGINE_SCHEMA


@pytest.fixture
def sources(index, tmp_path, monkeypatch):
    from webui.phrame_webui.sources import Sources

    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(tmp_path / "excluded.json"))
    return Sources(index)


def test_events_and_their_counts(sources) -> None:
    events = {event["name"]: event["count"] for event in sources.overview()["events"]}
    # the unnamed group spans both sources: a focus is a name, not a source
    assert events == {"": 2, "Jitka": 1, "Martin": 2}


def test_the_same_event_name_is_never_listed_twice(sources) -> None:
    """Tapping a row asks for a *name*; listing one name per source would offer
    two rows that select the same photos."""
    names = [event["name"] for event in sources.overview()["events"]]
    assert len(names) == len(set(names))


def test_one_card_per_source_with_its_span(sources) -> None:
    overview = sources.overview()
    by_name = {source["name"]: source for source in overview["sources"]}
    assert set(by_name) == {"Drive", "Local"}
    assert by_name["Local"]["count"] == 4
    assert by_name["Local"]["oldest"] == "2020-12-31T23:00:00"
    assert by_name["Local"]["newest"] == "2022-01-01T09:00:00"
    assert by_name["Drive"]["count"] == 1


def test_the_total_is_the_whole_library(sources) -> None:
    assert sources.overview()["total"] == len(ROWS)


# -- the Drive folders' display metadata (link, name, owner) ------------------
# The engine's full scan records each configured Drive folder's name, owner and
# cloud link in the index's ``source_state``; the tab reads them back so a
# folder is shown as what it is, with a link out to Google Drive.


def _index_with_drive_meta(tmp_path, rows) -> Path:
    """An index carrying ``source_state`` rows (source, key, value)."""
    import json as _json
    import sqlite3 as _sqlite3

    path = tmp_path / "photos.db"
    with _sqlite3.connect(path) as connection:
        connection.executescript(SCHEMA)
        connection.execute(
            "CREATE TABLE source_state ("
            " source TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,"
            " PRIMARY KEY (source, key))"
        )
        connection.executemany(
            "INSERT INTO source_state (source, key, value) VALUES (?, ?, ?)",
            [
                (source, key, _json.dumps(value) if not isinstance(value, str) else value)
                for source, key, value in rows
            ],
        )
    return path


def test_drive_folder_metadata_is_read_for_the_tab(tmp_path, monkeypatch) -> None:
    from webui.phrame_webui.sources import Sources

    path = _index_with_drive_meta(
        tmp_path,
        [
            (
                "Drive",
                "meta:1AbCdEf",
                {
                    "name": "Cesta",
                    "owner_name": "Alena",
                    "owner_email": "alena@example.com",
                    "link": "https://drive.google.com/drive/folders/1AbCdEf",
                },
            )
        ],
    )
    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(tmp_path / "excluded.json"))
    assert Sources(path).overview()["drive_meta"] == {
        "1AbCdEf": {
            "name": "Cesta",
            "owner_name": "Alena",
            "owner_email": "alena@example.com",
            "link": "https://drive.google.com/drive/folders/1AbCdEf",
        }
    }


def test_unreadable_and_foreign_metadata_rows_are_skipped(tmp_path, monkeypatch) -> None:
    """One bad record must not take the tab down, and another source's rows are
    not this source's; the readable one still comes through, with empty extras
    for the fields it did not carry."""
    from webui.phrame_webui.sources import Sources

    path = _index_with_drive_meta(
        tmp_path,
        [
            ("Drive", "meta:good", {"name": "Good"}),
            ("Drive", "meta:bad", "not json at all"),
            ("Local", "meta:foreign", {"name": "Not drive"}),
        ],
    )
    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(tmp_path / "excluded.json"))
    assert Sources(path).overview()["drive_meta"] == {
        "good": {"name": "Good", "owner_name": "", "owner_email": "", "link": ""}
    }


def test_an_index_without_the_state_table_still_opens(sources) -> None:
    """The metadata is a convenience: an index without ``source_state`` yields no
    extras rather than a broken tab."""
    overview = sources.overview()
    assert overview["drive_meta"] == {}
    assert "error" not in overview


# -- how much each configured Drive folder holds ------------------------------
# All Drive folders share the one ``Drive`` source, so the per-source query
# cannot split them. The engine records the root folder every photo was listed
# under (``root:<photo id>`` in ``source_state``), and the tab counts each
# configured folder separately through it -- the per-folder count, date range
# and conversion progress the folder cards show, like a local folder's.


def _index_with_drive_roots(tmp_path, photos, conversions=()) -> Path:
    """An index whose Drive photos are attributed to configured root folders.

    ``photos`` is a list of ``(photo id, created, root folder id)`` -- the
    ``root:`` records the engine stores; ``conversions`` is a list of
    ``(photo id, status)`` rows for the watcher's ``conversion_status`` table
    (all with a fresh ``updated``, so a pending photo reads as *running*).
    """
    from webui.phrame_webui.sources import TIME_FORMAT

    path = tmp_path / "photos.db"
    with sqlite3.connect(path) as connection:
        # the watcher's table only when there is something to record: an index
        # without it reports no conversion progress (``conversion: None``), the
        # same graceful degradation the per-source bars have
        connection.executescript(SCHEMA + (CONVERSION_SCHEMA if conversions else ""))
        connection.execute(
            "CREATE TABLE source_state ("
            " source TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,"
            " PRIMARY KEY (source, key))"
        )
        connection.executemany(
            "INSERT INTO photos (source, id, created, shown, event, signature)"
            " VALUES ('Drive', ?, ?, 0, NULL, NULL)",
            [(pid, created) for pid, created, _root in photos],
        )
        connection.executemany(
            "INSERT INTO source_state (source, key, value) VALUES ('Drive', ?, ?)",
            [(f"root:{pid}", root) for pid, _created, root in photos],
        )
        if conversions:
            now = datetime.now().strftime(TIME_FORMAT)
            created_by_id = {pid: created for pid, created, _root in photos}
            connection.executemany(
                "INSERT INTO conversion_status (source, id, created, status, signature,"
                " updated, duration) VALUES ('Drive', ?, ?, ?, 'sig', ?, 1.0)",
                [(pid, created_by_id[pid], status, now) for pid, status in conversions],
            )
    return path


def test_each_drive_folder_counts_its_own_photos(tmp_path, monkeypatch) -> None:
    """Every configured Drive folder gets its own count and date range, not the
    source's whole-library totals: the index records which folder each photo
    came from, so the cards can show per-folder numbers like local folders."""
    path = _index_with_drive_roots(
        tmp_path,
        [
            ("d1", "2021-05-02T10:00:00", "folder-a"),
            ("d2", "2021-06-02T10:00:00", "folder-a"),
            ("d3", "2020-01-01T08:00:00", "folder-b"),
        ],
    )
    overview = sources_for(path, tmp_path, monkeypatch).overview()
    assert overview["drive_root_stats"] == {
        "folder-a": {
            "count": 2,
            "oldest": "2021-05-02T10:00:00",
            "newest": "2021-06-02T10:00:00",
            "conversion": None,
        },
        "folder-b": {
            "count": 1,
            "oldest": "2020-01-01T08:00:00",
            "newest": "2020-01-01T08:00:00",
            "conversion": None,
        },
    }


def test_each_drive_folder_reports_the_watcher_progress(tmp_path, monkeypatch) -> None:
    """The conversion bar is per folder too: the folder's kept photos and the
    watcher's records join through the same ``root:`` attribution."""
    path = _index_with_drive_roots(
        tmp_path,
        [
            ("d1", "2021-05-02T10:00:00", "folder-a"),
            ("d2", "2021-06-02T10:00:00", "folder-a"),
            ("d3", "2020-01-01T08:00:00", "folder-a"),
        ],
        conversions=[("d1", "converted"), ("d2", "converted")],
    )
    overview = sources_for(path, tmp_path, monkeypatch).overview()
    assert overview["drive_root_stats"]["folder-a"]["conversion"] == {
        "total": 3,
        "converted": 2,
        "failed": 0,
        "running": True,
        "queued": True,
    }


def test_an_unattributed_index_has_no_per_folder_counts(tmp_path, monkeypatch) -> None:
    """An index the engine has not attributed to folders yet (no ``root:``
    records -- one predating the recording) yields no per-folder stats; the tab
    falls back to the Drive source's totals rather than showing nothing."""
    path = _index_with_drive_meta(tmp_path, [("Drive", "meta:1AbCdEf", {"name": "Cesta"})])
    overview = sources_for(path, tmp_path, monkeypatch).overview()
    assert overview["drive_root_stats"] == {}


def test_a_duplicate_is_counted_once(tmp_path, monkeypatch) -> None:
    """The same picture indexed from two sources is one photo, not two: the tab
    counts the kept copy only, so the event counts add up to the library's real
    size instead of double-counting every duplicate (the 2026-12-30 frame case:
    the empty group claimed more photos than the library held)."""
    from webui.phrame_webui.sources import Sources

    path = tmp_path / "photos.db"
    with sqlite3.connect(path) as connection:
        connection.executescript(SCHEMA)
        connection.executemany(
            "INSERT INTO photos (source, id, created, shown, event, signature)"
            " VALUES (?, ?, ?, 0, ?, ?)",
            [
                # the same content under both sources: one photo, one count
                ("Drive", "d1", "2021-05-02T10:00:00", "Martin", "sig-shared"),
                ("Local", "/p/Martin/a.jpg", "2021-05-02T10:00:00", "Martin", "sig-shared"),
                # a photo only one source has: counted once
                ("Local", "/p/Jitka/c.jpg", "2020-12-31T23:00:00", "Jitka", "sig-only"),
            ],
        )
    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(tmp_path / "excluded.json"))
    events_list = cast("list[dict[str, object]]", Sources(path).overview()["events"])
    events = {event["name"]: event["count"] for event in events_list}
    # the shared photo is counted once (Martin: 1, not 2); Jitka: 1
    assert events == {"Martin": 1, "Jitka": 1}
    assert Sources(path).overview()["total"] == 2


# -- conversion progress ---------------------------------------------------
#
# The Sources and Events tabs draw a progress bar on whatever the pre-convert
# watcher is converting right now. The watcher writes a row to the engine's
# ``conversion_status`` table after every photo it passes (converted or
# failed), so the tab joins its own records onto the photos: a group whose
# most recent record is fresh *and* still has photos pending is being worked
# on; a stopped or finished watcher leaves the bars off.

CONVERSION_SCHEMA = """
CREATE TABLE conversion_status (
    source TEXT NOT NULL, id TEXT NOT NULL, created TEXT NOT NULL,
    status TEXT NOT NULL, signature TEXT NOT NULL,
    updated TEXT NOT NULL, duration REAL, PRIMARY KEY (source, id, created)
);
"""


def make_converting_index(path: Path, records, now=None) -> Path:
    """The standard library rows plus the watcher's ``records``.

    ``records`` are ``(source, id, created, status, updated)`` tuples; the
    signature and duration are settled values -- the progress match never
    reads them, the engine's freshness gate does.
    """
    from webui.phrame_webui.sources import TIME_FORMAT

    now = now if now is not None else datetime.now().strftime(TIME_FORMAT)
    with sqlite3.connect(path) as connection:
        connection.executescript(SCHEMA + CONVERSION_SCHEMA)
        connection.executemany(
            "INSERT INTO photos (source, id, created, shown, event, signature)"
            " VALUES (?, ?, ?, 0, ?, ?)",
            ROWS,
        )
        connection.executemany(
            "INSERT INTO conversion_status (source, id, created, status, signature,"
            " updated, duration) VALUES (?, ?, ?, ?, 'sig', ?, 1.0)",
            [
                (source, ident, created, status, now if updated is None else updated)
                for source, ident, created, status, updated in records
            ],
        )
    return path


@pytest.fixture
def converting(tmp_path):
    """An index with the watcher half done through the library.

    The Local event (Martin) is half converted with fresh records; Drive holds
    one failed photo; Jitka and the unnamed group's local photo were never
    touched -- except the unnamed group, whose Drive photo failed a moment
    ago, so the group still has pending work under a fresh record.
    """
    path = make_converting_index(
        tmp_path / "converting.db",
        [
            # Martin/a.jpg and Martin/b.jpg are half the Local source
            ("Local", ROWS[0][1], ROWS[0][2], "converted", None),
            ("Local", ROWS[1][1], ROWS[1][2], "converted", None),
            # the Drive photo failed: settled, not pending
            ("Drive", "1AbCdEf", "2019-07-08T09:00:00", "failed", None),
        ],
    )
    return path


def sources_for(path, tmp_path, monkeypatch):
    from webui.phrame_webui.sources import Sources

    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(tmp_path / "excluded.json"))
    return Sources(path)


def test_a_converting_source_reports_its_progress(converting, tmp_path, monkeypatch) -> None:
    overview = sources_for(converting, tmp_path, monkeypatch).overview()
    local = next(s for s in overview["sources"] if s["name"] == "Local")
    assert local["conversion"] == {
        "total": 4,
        "converted": 2,
        "failed": 0,
        "running": True,
        "queued": True,
    }


def test_a_source_whose_only_photo_failed_is_not_running(converting, tmp_path, monkeypatch) -> None:
    """A failure is settled for the bar: a group with nothing left to convert
    shows no progress, even though its most recent record is fresh."""
    overview = sources_for(converting, tmp_path, monkeypatch).overview()
    drive = next(s for s in overview["sources"] if s["name"] == "Drive")
    assert drive["conversion"] == {
        "total": 1,
        "converted": 0,
        "failed": 1,
        "running": False,
        "queued": False,
    }


def test_stale_records_leave_a_dimmed_bar(tmp_path, monkeypatch) -> None:
    """The watcher stopped an hour ago: the progress it made stays on record
    but nothing runs, so the lit bar is off -- yet photos are still pending,
    so the group reads as queued and its bar stays on, dimmed. The freshness
    window is the difference between "converting now" and "waiting"."""
    from webui.phrame_webui.sources import TIME_FORMAT

    stale = (datetime.now() - timedelta(hours=1)).strftime(TIME_FORMAT)
    path = make_converting_index(
        tmp_path / "stale.db",
        [
            ("Local", ROWS[0][1], ROWS[0][2], "converted", stale),
            ("Local", ROWS[1][1], ROWS[1][2], "converted", stale),
        ],
        now=stale,
    )
    overview = sources_for(path, tmp_path, monkeypatch).overview()
    local = next(s for s in overview["sources"] if s["name"] == "Local")
    assert local["conversion"]["running"] is False
    assert local["conversion"]["queued"] is True
    assert local["conversion"]["converted"] == 2


def test_a_source_the_watcher_has_not_reached_reads_as_queued(tmp_path, monkeypatch) -> None:
    """The 2027-01-02 Mamka case: the share is indexed but the watcher converts
    newest first, so its photos sit at the end of the queue with no conversion
    records at all. The bar must still show -- dimmed, "waiting" -- instead of
    the tab saying nothing about a source with photos to convert."""
    path = make_converting_index(tmp_path / "queued.db", [])
    overview = sources_for(path, tmp_path, monkeypatch).overview()
    local = next(s for s in overview["sources"] if s["name"] == "Local")
    assert local["conversion"]["running"] is False
    assert local["conversion"]["queued"] is True
    assert local["conversion"]["converted"] == 0


def test_the_bar_is_off_when_everything_is_converted(tmp_path, monkeypatch) -> None:
    from webui.phrame_webui.sources import TIME_FORMAT

    now = datetime.now().strftime(TIME_FORMAT)
    path = make_converting_index(
        tmp_path / "done.db",
        [("Local", row[1], row[2], "converted", now) for row in ROWS if row[0] == "Local"],
    )
    overview = sources_for(path, tmp_path, monkeypatch).overview()
    local = next(s for s in overview["sources"] if s["name"] == "Local")
    assert local["conversion"]["running"] is False
    assert local["conversion"]["queued"] is False
    assert local["conversion"]["converted"] == local["conversion"]["total"]


def test_a_lost_duplicate_does_not_hold_the_bars_open(tmp_path, monkeypatch) -> None:
    """The 2027-01-02 frame case: the family folders are shared both locally
    and in the cloud, so every Local photo is a signature duplicate of a Drive
    one and the watcher never converts the Local copy. Counting it would keep
    Local's bar open forever -- the progress reads the kept copies only, like
    the event totals do."""
    from webui.phrame_webui.sources import TIME_FORMAT

    now = datetime.now().strftime(TIME_FORMAT)
    path = tmp_path / "dedup.db"
    with sqlite3.connect(path) as connection:
        connection.executescript(SCHEMA + CONVERSION_SCHEMA)
        connection.executemany(
            "INSERT INTO photos (source, id, created, shown, event, signature)"
            " VALUES (?, ?, ?, 0, ?, ?)",
            [
                # the Drive copy wins the dedup (its source name sorts first),
                # so the Local row is the lost duplicate
                ("Drive", "d1", "2021-05-02T10:00:00", "Martin", "sig-shared"),
                ("Local", "/p/Martin/a.jpg", "2021-05-02T10:00:00", "Martin", "sig-shared"),
            ],
        )
        connection.execute(
            "INSERT INTO conversion_status (source, id, created, status, signature,"
            " updated, duration) VALUES ('Drive', 'd1', '2021-05-02T10:00:00',"
            " 'converted', 'sig', ?, 1.0)",
            (now,),
        )
    overview = sources_for(path, tmp_path, monkeypatch).overview()
    by_name = {source["name"]: source for source in overview["sources"]}
    # Local holds only the lost duplicate: no kept copy, no conversion row,
    # no bar -- the raw source count still says the collection holds a file
    assert by_name["Local"]["conversion"] is None
    assert by_name["Local"]["count"] == 1
    # Drive's one kept copy is converted: settled, no bar
    assert by_name["Drive"]["conversion"] == {
        "total": 1,
        "converted": 1,
        "failed": 0,
        "running": False,
        "queued": False,
    }


def test_a_record_made_under_an_older_file_does_not_count(tmp_path, monkeypatch) -> None:
    """The engine's own freshness rule: a record only counts for the file it
    was made under. A photo whose ``created`` changed since the record was
    written reads as not-yet-converted again -- the same photo the engine
    would convert again."""
    from webui.phrame_webui.sources import TIME_FORMAT

    now = datetime.now().strftime(TIME_FORMAT)
    path = make_converting_index(
        tmp_path / "changed.db",
        [
            # the record carries an older ``created`` than the indexed photo
            ("Local", ROWS[0][1], "2020-01-01T00:00:00", "converted", now),
        ],
    )
    overview = sources_for(path, tmp_path, monkeypatch).overview()
    local = next(s for s in overview["sources"] if s["name"] == "Local")
    assert local["conversion"]["converted"] == 0


def test_an_event_carries_the_progress_of_its_kept_photos(
    converting, tmp_path, monkeypatch
) -> None:
    """The unnamed group spans the failed Drive photo and the untouched local
    one: pending work under a fresh record, so its bar is on. The finished
    Martin event is not running, and Jitka (never touched) has no fresh
    record at all."""
    overview = sources_for(converting, tmp_path, monkeypatch).overview()
    events = {event["name"]: event["conversion"] for event in overview["events"]}
    assert events[""] == {
        "total": 2,
        "converted": 0,
        "failed": 1,
        "running": True,
        "queued": True,
    }
    assert events["Martin"]["running"] is False
    assert events["Martin"]["queued"] is False
    # Jitka was never touched: nothing runs, but its photos are pending, so
    # the event reads as queued (a dimmed bar) rather than silently absent
    assert events["Jitka"]["running"] is False
    assert events["Jitka"]["queued"] is True
    assert events["Jitka"]["converted"] == 0


def test_an_index_without_the_table_reports_no_progress(sources) -> None:
    """An index predating the watcher has no ``conversion_status``: the bars
    are a convenience and must not take the whole tab down over them."""
    overview = sources.overview()
    assert all(source["conversion"] is None for source in overview["sources"])
    assert all(event["conversion"] is None for event in overview["events"])
    assert "error" not in overview


def test_playing_an_event_is_a_request_not_a_setting(sources, tmp_path) -> None:
    sources.play("Martin")
    assert read_focus() == EventFocus("Martin")
    overview = sources.overview()
    assert overview["focus"] == {"event": "Martin", "label": "Martin"}


def test_playing_everything_clears_the_request(sources) -> None:
    sources.play("Martin")
    sources.play(None)
    assert read_focus() is None
    assert sources.overview()["focus"] is None


def test_a_missing_index_leaves_the_tab_usable(tmp_path, monkeypatch) -> None:
    """The index is still being created right after a reflash, or the engine
    holds it; the tab must show an empty library and say why, not break."""
    from webui.phrame_webui.sources import Sources

    monkeypatch.setenv("PHRAME_EVENT_FOCUS", str(tmp_path / "focus.json"))
    overview = Sources(tmp_path / "nowhere.db").overview()
    assert overview["events"] == []
    assert overview["total"] == 0
    assert overview["error"]


# -- hiding an event -------------------------------------------------------
#
# A different lifetime from the focus: the focus is a visit in tmpfs, the
# exclusion list is a curation decision on the SD card that outlives a reboot.


def test_hiding_an_event_is_listed_and_stays_hidden(sources) -> None:
    sources.hide("Martin")
    overview = sources.overview()
    assert overview["excluded"] == [{"name": "Martin", "label": "Martin"}]
    # the event is still in the library: hiding it is not a deletion
    assert {event["name"] for event in overview["events"]} == {"", "Jitka", "Martin"}
    assert read_excluded() == frozenset({"Martin"})


def test_the_photos_without_an_event_are_hidden_under_their_label(sources) -> None:
    """The unnamed group is a real group, and the tab has to say what it hid."""
    sources.hide("")
    assert sources.overview()["excluded"] == [{"name": "", "label": UNNAMED_LABEL}]


def test_showing_an_event_again(sources) -> None:
    sources.hide("Martin")
    sources.show("Martin")
    assert sources.overview()["excluded"] == []
    assert read_excluded() == frozenset()


def test_hiding_something_that_is_already_hidden_is_not_a_change(sources) -> None:
    sources.hide("Martin")
    sources.hide("Martin")
    assert [event["name"] for event in sources.overview()["excluded"]] == ["Martin"]


def test_hiding_ends_a_visit_to_the_same_event(sources) -> None:
    """A focus on the event that was just hidden is over: the ordering plugin
    would drop it at the next photo change, the tab reports it straight away
    rather than show a request the frame will ignore."""
    sources.play("Martin")
    sources.hide("Martin")
    assert read_focus() is None
    assert sources.overview()["focus"] is None


def test_hiding_another_event_leaves_the_visit_alone(sources) -> None:
    sources.play("Martin")
    sources.hide("Jitka")
    assert read_focus() == EventFocus("Martin")


def test_a_corrupt_exclusion_list_leaves_the_tab_usable(tmp_path, monkeypatch) -> None:
    """A hand-edited file must not break the tab -- or the frame's slideshow."""
    from webui.phrame_webui.sources import Sources

    path = tmp_path / "excluded.json"
    path.write_text("not json", encoding="utf-8")
    monkeypatch.setenv("PHRAME_EXCLUDED_EVENTS", str(path))
    overview = Sources(tmp_path / "nowhere.db").overview()
    assert overview["excluded"] == []


def test_the_tab_never_writes_the_index(index) -> None:
    """It is a read-only window onto the engine's database (the engine owns the
    writes), so reading it must not change a byte of it."""
    from webui.phrame_webui.sources import Sources

    before = index.read_bytes()
    Sources(index).overview()
    assert index.read_bytes() == before


# -- the focused walk ------------------------------------------------------


def event_photos(event: str, count: int, start: datetime = NOW) -> list[Photo]:
    """``count`` photos of one event, ``img_00`` the **oldest** -- so the
    chronological order a focused walk follows is ``img_00, img_01, ...``."""
    return [
        Photo(
            f"{event}/img_{i:02d}.jpg",
            "Local",
            start - timedelta(hours=count - 1 - i),
            event=event,
        )
        for i in range(count)
    ]


def make_policy(seed: int = 7) -> EventBatchPolicy:
    return EventBatchPolicy(PolicyConfig(), rng=random.Random(seed), now=lambda: NOW)


def shown(policy: EventBatchPolicy) -> str:
    """The id of the photo the policy drew -- failing loudly instead of
    type-checking ``None`` at every assertion."""
    photo = policy.next()
    assert photo is not None
    return photo.id


def shown_n(policy: EventBatchPolicy, count: int) -> list[str]:
    return [shown(policy) for _ in range(count)]


def stepped_back(policy: EventBatchPolicy) -> str:
    """The id of the photo ``previous`` stepped back to."""
    photo = policy.previous()
    assert photo is not None
    return photo.id


def test_focus_shows_only_that_event_chronologically() -> None:
    policy = make_policy()
    policy.set_candidates(event_photos("Martin", 6) + event_photos("Jitka", 6))
    policy.set_focus("Martin")
    assert shown_n(policy, 6) == [f"Martin/img_{i:02d}.jpg" for i in range(6)]


def test_a_focus_never_draws_another_event() -> None:
    """The point of the feature: no batch from elsewhere interrupts the visit."""
    policy = make_policy()
    policy.set_candidates(event_photos("Martin", 4) + event_photos("Jitka", 40))
    policy.set_focus("Martin")
    for _ in range(40):
        photo = policy.next()
        assert photo is None or photo.id.startswith("Martin/")


def test_exhausting_the_focus_reports_so() -> None:
    """``None`` is how the plugin learns the visit is over and ends it."""
    policy = make_policy()
    policy.set_candidates(event_photos("Martin", 3))
    policy.set_focus("Martin")
    shown = [policy.next() for _ in range(3)]
    assert all(photo is not None for photo in shown)
    assert policy.next() is None


def test_prev_walks_back_inside_the_focus() -> None:
    """prev steps back through the visit and stops at the event's first photo.

    Stopping there -- instead of wandering into the library's history -- is what
    keeps the visit coherent: the owner asked to see this event. "Stopping"
    means *staying on* the first photo, not reporting nothing: a ``None`` here
    would hand the choice to the engine's own draw and show another event's
    photo, which is what the frame did before.
    """
    policy = make_policy()
    policy.set_candidates(event_photos("Martin", 5))
    policy.set_focus("Martin")
    assert shown_n(policy, 3) == [
        "Martin/img_00.jpg",
        "Martin/img_01.jpg",
        "Martin/img_02.jpg",
    ]
    # stepping back shows the photo *before* the one on screen -- as prev does
    # anywhere else -- and never re-shows the current one
    assert stepped_back(policy) == "Martin/img_01.jpg"
    assert stepped_back(policy) == "Martin/img_00.jpg"
    # ... and at the event's first photo, prev stays on it rather than leaving
    # the focused event
    stepped = policy.previous()
    assert stepped is not None
    assert stepped.id == "Martin/img_00.jpg"
    # stepping forward again replays what prev stepped over
    assert shown(policy) == "Martin/img_01.jpg"


def test_jump_goes_to_an_end_of_the_focused_event() -> None:
    """The First/Last request: the walk position follows the jump, so prev and
    next carry on from the photo that was jumped to."""
    policy = make_policy()
    policy.set_candidates(event_photos("Martin", 6))
    policy.set_focus("Martin")
    shown_n(policy, 3)  # the walk is mid-event, on img_02
    newest = policy.jump("last")
    assert newest is not None and newest.id == "Martin/img_05.jpg"  # the newest
    assert stepped_back(policy) == "Martin/img_04.jpg"  # ... and prev walks on
    oldest = policy.jump("first")
    assert oldest is not None and oldest.id == "Martin/img_00.jpg"
    assert shown(policy) == "Martin/img_01.jpg"  # next carries on from there
    assert policy.jump("last") == newest
    assert policy.next() is None  # the event is done


def test_focus_progress_tracks_the_walk() -> None:
    """The ordinal the main tab shows beside the focused event's name: the drawn
    photo's 1-based place in the event, and the event's photo count. It follows
    the walk -- next, previous and the jumps -- and reports nothing until a photo
    of the focused event has actually been drawn."""
    policy = make_policy()
    assert policy.focus_progress() is None  # nothing focused
    policy.set_candidates(event_photos("Martin", 6) + event_photos("Jitka", 4))
    policy.set_focus("Martin")
    assert policy.focus_progress() is None  # focused, but nothing drawn yet
    assert shown(policy) == "Martin/img_00.jpg"
    assert policy.focus_progress() == (1, 6)  # first of six
    shown(policy)  # img_01
    assert policy.focus_progress() == (2, 6)
    stepped_back(policy)  # back to img_00
    assert policy.focus_progress() == (1, 6)
    assert policy.jump("last") is not None
    assert policy.focus_progress() == (6, 6)  # last of six
    assert policy.jump("first") is not None
    assert policy.focus_progress() == (1, 6)
    policy.set_focus(None)
    assert policy.focus_progress() is None  # the focus is gone


def test_a_jump_without_a_focus_draws_nothing() -> None:
    policy = make_policy()
    policy.set_candidates(event_photos("Martin", 4))
    assert policy.jump("first") is None
    assert policy.jump("last") is None


def test_an_unknown_jump_kind_is_a_bug() -> None:
    policy = make_policy()
    policy.set_candidates(event_photos("Martin", 4))
    policy.set_focus("Martin")
    with pytest.raises(ValueError):
        policy.jump("middle")


def test_asking_again_does_not_restart_the_event() -> None:
    """The plugin re-reads the request on every photo change; the same request
    must not send the visit back to its start."""
    policy = make_policy()
    policy.set_candidates(event_photos("Martin", 6))
    policy.set_focus("Martin")
    policy.next()
    policy.next()
    policy.set_focus("Martin")
    assert shown(policy) == "Martin/img_02.jpg"


def test_a_different_focus_starts_over() -> None:
    policy = make_policy()
    policy.set_candidates(event_photos("Martin", 6) + event_photos("Jitka", 6))
    policy.set_focus("Martin")
    policy.next()
    policy.next()
    policy.set_focus("Jitka")
    assert shown(policy) == "Jitka/img_00.jpg"


def test_clearing_the_focus_resumes_the_library() -> None:
    policy = make_policy()
    policy.set_candidates(event_photos("Martin", 4) + event_photos("Jitka", 4))
    policy.set_focus("Martin")
    policy.next()
    policy.set_focus(None)
    drawn = set(shown_n(policy, 8))
    assert drawn  # the normal draw resumes and may reach both events
    assert policy.focused_event() is None


def test_the_photos_without_an_event_can_be_focused() -> None:
    """The empty name is the group of photos whose folder gives no event."""
    policy = make_policy()
    policy.set_candidates(
        [Photo("loose.jpg", "Local", NOW - timedelta(days=1), event="")] + event_photos("Martin", 4)
    )
    policy.set_focus("")
    assert shown(policy) == "loose.jpg"
    assert policy.next() is None


def test_focusing_an_event_that_is_not_there_ends_at_once() -> None:
    policy = make_policy()
    policy.set_candidates(event_photos("Martin", 4))
    policy.set_focus("never seen")
    assert policy.next() is None


def test_the_walk_survives_the_photo_change_boundary() -> None:
    """Every photo change rebuilds the policy from the process state, so the
    focused event's position has to round trip through it."""
    first = make_policy()
    first.set_candidates(event_photos("Martin", 6))
    first.set_focus("Martin")
    first.next()
    first.next()
    state = first.state()

    second = make_policy()
    second.set_candidates(event_photos("Martin", 6))
    second.restore(state)
    second.set_focus("Martin")  # the request is still on file
    assert shown(second) == "Martin/img_02.jpg"


def test_a_dropped_focus_does_not_keep_its_position() -> None:
    """ "Play everything" ends the visit; the position of the dropped event must
    not carry over into the resumed library draw."""
    first = make_policy()
    first.set_candidates(event_photos("Martin", 6))
    first.set_focus("Martin")
    first.next()
    first.next()
    state = first.state()

    second = make_policy()
    second.set_candidates(event_photos("Martin", 6))
    second.restore(state)
    assert second.focused_event() == "Martin"  # restored from the state ...
    second.set_focus(None)  # ... and then dropped by the owner's choice
    assert second.focused_event() is None
    assert second.next() is not None  # the normal draw carries on


def test_an_empty_event_name_survives_the_state_round_trip() -> None:
    """The unnamed group is focused with ``""``, which must not be confused
    with "no focus" on the way back through the state."""
    policy = make_policy()
    policy.set_focus("")
    assert policy.state()["focus"] == ""
    restored = make_policy()
    restored.restore(policy.state())
    assert restored.focused_event() == ""


def test_a_corrupt_position_falls_back_to_the_start() -> None:
    policy = make_policy()
    policy.set_candidates(event_photos("Martin", 4))
    policy.restore({"focus": "Martin", "focus_position": "not a number"})
    policy.set_focus("Martin")
    assert shown(policy) == "Martin/img_00.jpg"


# -- the two ends agree ----------------------------------------------------


def test_the_names_the_tab_shows_are_the_ones_the_policy_groups() -> None:
    """The tab lists ``photos.event`` verbatim (NULL as the empty name, which is
    what its SQL's COALESCE produces); the policy groups by the same column, so
    every name the tab offers must select exactly its photos."""
    candidates = [
        Photo(path, source, datetime.fromisoformat(created), event=event)
        for source, path, created, event, _signature in ROWS
    ]
    roots = {"Local": "/home/pi/photos-orig"}
    groups, _by_id = group_by_event(candidates, PolicyConfig().rules, roots)
    listed = {"" if event is None else event for _s, _p, _c, event, _sig in ROWS}
    assert listed == set(groups)


def test_writing_a_focus_from_the_tab_is_what_the_policy_reads(sources) -> None:
    sources.play("Martin")
    assert read_focus() == EventFocus("Martin")
    write_focus("Jitka")  # a second tap replaces the first
    assert read_focus() == EventFocus("Jitka")
