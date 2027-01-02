"""The Sources tab: what the frame has indexed, and playing one event.

Two things the owner wants to see from the phone (task 6):

* the frame's **sources** -- which collections feed the library and how much of
  it each one contributes;
* the **indexed structure** -- the events derived from the folder structure,
  with the ability to show **just one event** for a while.

The index is the engine's SQLite database, read here **read-only**. That is a
deliberate exception to "the engine's REST API is the only control plane": the
API cannot say what is in the library (it has no photo-listing endpoint), and
the alternative -- a new engine endpoint per phone button -- would grow the
rebasable patch series for something the database already answers (ADR 0020).
The connection is opened ``mode=ro`` and ``query_only``, so this code cannot
write to the index even by accident.

Choosing an event is *not* done here: it is a request written to the focus file
(:mod:`plugins.phrame_common.focus`), which the ordering plugin picks up on the
next photo change. A focus is momentary and lives in tmpfs, so it costs the SD
card nothing and a reboot clears it (ADR 0018).

Hiding one is a different thing and lives in its own file
(:mod:`plugins.phrame_common.exclusions`): a curation decision on the SD card
that outlives the frame. Both are one small JSON file the ordering plugin reads
on the next photo change, so neither needs an engine endpoint.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from plugins.phrame_common.exclusions import (
    add_exclusion,
    read_excluded,
    remove_exclusion,
)
from plugins.phrame_common.focus import (
    UNNAMED_LABEL,
    EventFocus,
    clear_focus,
    read_focus,
    write_focus,
)

logger = logging.getLogger(__name__)

#: The engine's photo index: ``EPIFRAME_DATA_DIR`` plus the engine's
#: ``photo_db_file`` (its default), which is what ``phrame-engine.service``
#: resolves to on a frame.
DEFAULT_INDEX = Path("/var/lib/phrame/data/photos.db")
INDEX_ENV = "PHRAME_PHOTO_INDEX"

#: How long to wait for the engine's writer before giving up. The index is in
#: WAL mode (engine patch 0024), so a reader normally does not meet a writer at
#: all; a GROUP BY over a few thousand rows takes milliseconds, so this only
#: trips when the engine is really busy -- and then the tab degrades instead of
#: hanging the page.
BUSY_TIMEOUT_SECONDS = 2.0

# The engine's dedup rule (patch 0022 UNIQUE_SIGNATURE): the same picture
# indexed from two sources -- a local folder and a cloud folder -- is one photo
# in the library, shown once. A copy is a *kept* copy (the one drawn) unless an
# earlier copy by ``(source, id)`` already holds its signature. The tab counts
# these kept copies, so its numbers add up to the photos actually drawn instead
# of to the raw rows, which count every duplicate once per source.
_KEPT_COPY = """photos.signature IS NULL OR NOT EXISTS (
         SELECT 1 FROM photos AS duplicate
          WHERE duplicate.signature = photos.signature
            AND (duplicate.source, duplicate.id) < (photos.source, photos.id))"""

# The events with how much of the library each holds. ``event`` is the indexed
# column, so photos the sync has not filled yet (NULL) read as "no event" and
# form one group. Only the kept (deduplicated) copies are counted -- the same
# rule the engine draws by -- so the per-event counts sum to the library's real
# size and no single event can claim more photos than the library holds.
#
# The events are grouped by *name alone*, not per source: that is exactly how
# the ordering plugin groups them, and a focus is a name (see
# :mod:`plugins.phrame_common.focus`). Grouping per source instead would list
# the same name twice and let a tap on one of them select photos of both.
EVENTS_SQL = f"""
    SELECT COALESCE(photos.event, '') AS event, COUNT(*) AS count,
           MIN(photos.created) AS oldest, MAX(photos.created) AS newest,
           GROUP_CONCAT(DISTINCT photos.source) AS sources
      FROM photos
     WHERE {_KEPT_COPY}
     GROUP BY event
     ORDER BY event
"""

# How much each *source* holds -- its own files, duplicates included. This is
# deliberately the raw count, not the deduplicated one: a source is a collection
# ("the Drive folder holds 1425 files"), and the deduplicated kept-copy count
# would fold almost everything into whichever source sorts first and read as a
# bug ("Local: 1 photo"). The kept-copy total is the library total below.
SOURCES_SQL = """
    SELECT source, COUNT(*) AS count,
           MIN(created) AS oldest, MAX(created) AS newest
      FROM photos
     GROUP BY source
     ORDER BY source
"""

#: The index's own text timestamp format (``epiframe.photos.index.TIME_FORMAT``,
#: naive local time), so the freshness check below is a plain string comparison.
TIME_FORMAT = "%Y-%m-%dT%H:%M:%S"

#: How recently the pre-convert watcher must have written a conversion record
#: for a group to count as *running*. The watcher records a row after every
#: photo it converts (about one every 10-30 s on the bench frame), but a single
#: big photo can take minutes on a slow card, so the window is generous: a bar
#: that lingers a little after the watcher stopped is harmless, a bar that
#: vanishes while the watcher works is not.
CONVERSION_RUNNING_WINDOW = timedelta(minutes=5)

# Conversion progress: how much of a source (or event) the pre-convert watcher
# has made already. The match is the engine's own rule (the gate in
# ``GATED_CANDIDATES``): a record only counts for the file it was made under,
# so a photo whose file changed since reads as not-yet-converted again. A
# photo without a record is not-yet-converted -- no row is written until there
# is something to record.
CONVERSION_MATCH = """
    LEFT JOIN conversion_status cs
      ON cs.source = photos.source AND cs.id = photos.id
     AND cs.created = photos.created
"""

# The same totals per source and per event: how many photos the group holds,
# how many are converted and failed, and when the group's most recent record
# was written (the freshness the "running" verdict reads).
#
# Both count the **kept copies only** -- the deduplicated set the slideshow draws
# from and the watcher converts. A photo that loses the dedup (a family folder
# shared both locally and in the cloud) is never converted, so counting it would
# hold a source's bar open forever: the frame case of 2027-01-02, where Local
# read "408 of 1425 converted" while its 1424 duplicates would never convert.
SOURCE_CONVERSION_SQL = f"""
    SELECT photos.source, COUNT(*) AS count,
           SUM(cs.status = 'converted') AS converted,
           SUM(cs.status = 'failed') AS failed,
           MAX(cs.updated) AS updated
      FROM photos
    {CONVERSION_MATCH}
     WHERE {_KEPT_COPY}
     GROUP BY photos.source
"""

EVENT_CONVERSION_SQL = f"""
    SELECT COALESCE(photos.event, '') AS event, COUNT(*) AS count,
           SUM(cs.status = 'converted') AS converted,
           SUM(cs.status = 'failed') AS failed,
           MAX(cs.updated) AS updated
      FROM photos
    {CONVERSION_MATCH}
     WHERE {_KEPT_COPY}
     GROUP BY photos.event
"""

#: The engine's Google Drive source name (``epiframe.sources.drive.DRIVE_SOURCE``)
#: and the ``source_state`` key prefix the full scan stores each configured root
#: folder's display metadata under (name, owner, link -- what the Sources tab
#: shows next to the folder). The engine writes them; this reads them back.
DRIVE_SOURCE = "Drive"
DRIVE_META_PREFIX = "meta:"
DRIVE_META_SQL = "SELECT key, value FROM source_state WHERE source = ? AND key LIKE ?"

#: The ``source_state`` key prefix the engine stores each Drive photo's
#: configured root folder under (``root:<photo id>`` -> folder id; the engine's
#: ``epiframe.sources.drive.PHOTO_ROOT_KEY``). A photo's recorded path is
#: relative to its own root, so with several configured folders the index
#: cannot tell the roots apart from it -- the engine records the root of every
#: photo, and the tab counts each configured folder separately through it.
DRIVE_ROOT_PREFIX = "root:"

# How much each configured Drive folder holds -- the same raw count a source
# card shows -- and its date span. All Drive folders share the one ``Drive``
# source, so this is the one place a per-folder number can come from.
DRIVE_ROOT_STATS_SQL = f"""
    SELECT ss.value AS root, COUNT(*) AS count,
           MIN(photos.created) AS oldest, MAX(photos.created) AS newest
      FROM photos
      JOIN source_state ss
        ON ss.source = photos.source AND ss.key = '{DRIVE_ROOT_PREFIX}' || photos.id
     WHERE photos.source = '{DRIVE_SOURCE}'
     GROUP BY ss.value
"""

# The same folders with the pre-convert watcher's progress on their kept photos
# (the deduplicated set the watcher converts), so a folder card bars like any
# source row. Kept copies only, like the per-source and per-event bars.
DRIVE_ROOT_CONVERSION_SQL = f"""
    SELECT ss.value AS root, COUNT(*) AS count,
           SUM(cs.status = 'converted') AS converted,
           SUM(cs.status = 'failed') AS failed,
           MAX(cs.updated) AS updated
      FROM photos
      JOIN source_state ss
        ON ss.source = photos.source AND ss.key = '{DRIVE_ROOT_PREFIX}' || photos.id
    {CONVERSION_MATCH}
     WHERE photos.source = '{DRIVE_SOURCE}' AND {_KEPT_COPY}
     GROUP BY ss.value
"""


@dataclass(frozen=True)
class Source:
    """One source of the library: which collection it is and how much it holds."""

    name: str
    count: int
    oldest: str | None
    newest: str | None
    # conversion progress for this source (None when the index cannot say: no
    # conversion_status table, or the read failed); see ``_conversion``
    conversion: dict[str, object] | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "count": self.count,
            "oldest": self.oldest,
            "newest": self.newest,
            "conversion": self.conversion,
        }


@dataclass(frozen=True)
class Event:
    """One event of the indexed structure: the photos of one folder branch."""

    name: str  # "" is the group of photos with no event
    count: int
    oldest: str | None
    newest: str | None
    # the source(s) the event's kept photos come from, comma-separated; an event
    # can span sources when the same name exists in more than one collection
    sources: str = ""
    # conversion progress for this event's kept photos (None when the index
    # cannot say); see ``_conversion``
    conversion: dict[str, object] | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "count": self.count,
            "oldest": self.oldest,
            "newest": self.newest,
            "sources": self.sources,
            "conversion": self.conversion,
        }


class Sources:
    """The Sources tab's data and the "play this event" request."""

    def __init__(self, index: str | Path | None = None) -> None:
        self._index = Path(index or _default_index())

    # ------------------------------------------------------------------ reading

    def overview(self) -> dict[str, object]:
        """Everything the tab shows, in one payload.

        An index that cannot be read (missing, still being created, or locked by
        the engine) yields an empty tab and a note rather than a broken page.
        """
        try:
            # ``closing`` -- a bare ``with <connection>`` is a *transaction*
            # context (commit/rollback), not a close, so it would leak one
            # connection per read of the tab
            with closing(self._connect()) as connection:
                events = [_event(row) for row in connection.execute(EVENTS_SQL)]
                sources = [_source(row) for row in connection.execute(SOURCES_SQL)]
                drive_meta = self._read_drive_meta(connection)
                drive_root_stats = self._drive_root_stats(connection)
                by_source, by_event = self._conversion_progress(connection)
        except sqlite3.Error as error:
            logger.info("cannot read the photo index %s: %s", self._index, error)
            return {
                "sources": [],
                "events": [],
                "total": 0,
                "focus": self._focus_dict(),
                "excluded": self._excluded_list(),
                "drive_meta": {},
                "drive_root_stats": {},
                "error": str(error),
            }
        return {
            "sources": [
                replace(source, conversion=by_source.get(source.name)).as_dict()
                for source in sources
            ],
            "events": [
                replace(event, conversion=by_event.get(event.name)).as_dict() for event in events
            ],
            "total": sum(event.count for event in events),
            "focus": self._focus_dict(),
            "excluded": self._excluded_list(),
            "drive_meta": drive_meta,
            "drive_root_stats": drive_root_stats,
        }

    @staticmethod
    def _drive_root_stats(
        connection: sqlite3.Connection,
    ) -> dict[str, dict[str, object]]:
        """How much of the library each configured Drive folder holds.

        All Drive folders share the one ``Drive`` source, so the per-source
        query cannot split them; the engine records the root folder every photo
        was listed under (``root:<photo id>``), which is what makes a per-folder
        count possible -- the same raw count a source card shows, plus the date
        span and the watcher's progress on the folder's kept photos.

        An index the engine has not attributed to folders yet (no ``root:``
        records -- one predating the recording, or a listing still running)
        yields no stats for those folders and the tab falls back to the source's
        totals; an index without the ``conversion_status`` table keeps its counts
        and simply has no bars. Neither may take the whole tab down.
        """
        stats: dict[str, dict[str, object]] = {}
        try:
            rows = {row[0]: row for row in connection.execute(DRIVE_ROOT_STATS_SQL)}
        except sqlite3.Error as error:
            logger.debug("cannot read the Drive folder counts: %s", error)
            return stats
        conversion: dict[str, dict[str, object]] = {}
        cutoff = (datetime.now() - CONVERSION_RUNNING_WINDOW).strftime(TIME_FORMAT)
        try:
            conversion = {
                row[0]: _conversion(row, cutoff)
                for row in connection.execute(DRIVE_ROOT_CONVERSION_SQL)
            }
        except sqlite3.Error as error:
            logger.debug("cannot read the Drive folder conversion progress: %s", error)
        for root, row in rows.items():
            _root, count, oldest, newest = row
            stats[root] = {
                "count": int(count),
                "oldest": oldest,
                "newest": newest,
                "conversion": conversion.get(root),
            }
        return stats

    @staticmethod
    def _conversion_progress(
        connection: sqlite3.Connection,
    ) -> tuple[dict[str, dict[str, object]], dict[str, dict[str, object]]]:
        """Conversion progress by source and by event, for the progress bars.

        ``running`` is read off the records themselves: the watcher writes a
        row after every photo it converts, so a group whose most recent record
        is fresh *and* still has photos pending is being converted right now.
        A finished group (or one whose watcher stopped) keeps only its
        ``queued`` verdict -- the pending photos are still there, and the page
        draws them as a dimmed bar rather than none. Both queries count the
        kept copies only: a duplicate that loses the dedup is never converted,
        so counting it would hold a source's bar open forever.

        An index without the ``conversion_status`` table (one predating the
        pre-convert watcher) yields no progress -- the bars are a convenience,
        so neither may take the whole tab down over them.
        """
        cutoff = (datetime.now() - CONVERSION_RUNNING_WINDOW).strftime(TIME_FORMAT)
        try:
            by_source = {
                row[0]: _conversion(row, cutoff)
                for row in connection.execute(SOURCE_CONVERSION_SQL)
            }
            by_event = {
                row[0]: _conversion(row, cutoff) for row in connection.execute(EVENT_CONVERSION_SQL)
            }
        except sqlite3.Error as error:
            logger.debug("cannot read the conversion progress: %s", error)
            return {}, {}
        return by_source, by_event

    @staticmethod
    def _read_drive_meta(connection: sqlite3.Connection) -> dict[str, dict[str, str]]:
        """The Drive folders' display metadata, by folder id.

        The engine's full scan stores each configured root folder's name, owner
        and link in the index's ``source_state`` (key ``meta:<id>``); this reads
        them back for the Sources tab. A row that is not the JSON the engine
        wrote is skipped, and an index without the table (or that cannot be read)
        yields no metadata -- the extras are a convenience, so neither may take
        the whole tab down over them.
        """
        meta: dict[str, dict[str, str]] = {}
        try:
            rows = list(connection.execute(DRIVE_META_SQL, (DRIVE_SOURCE, DRIVE_META_PREFIX + "%")))
        except sqlite3.Error as error:
            logger.debug("cannot read the Drive folder metadata: %s", error)
            return meta
        for key, value in rows:
            folder_id = key[len(DRIVE_META_PREFIX) :]
            try:
                info = json.loads(value)
            except ValueError:
                continue
            if isinstance(info, dict):
                meta[folder_id] = {
                    str(field): str(info.get(field, ""))
                    for field in ("name", "owner_name", "owner_email", "link")
                }
        return meta

    def _connect(self) -> sqlite3.Connection:
        """A read-only connection: the engine owns the index's writes."""
        connection = sqlite3.connect(
            f"file:{self._index}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_SECONDS
        )
        connection.execute("PRAGMA query_only = ON")
        return connection

    # -------------------------------------------------------------------- focus

    def focus(self) -> EventFocus | None:
        """The event being shown alone right now, if any."""
        return read_focus()

    def _focus_dict(self) -> dict[str, str] | None:
        focus = read_focus()
        return {"event": focus.event, "label": focus.label} if focus else None

    def play(self, event: str | None) -> None:
        """Show only ``event``; ``None`` shows the whole library again."""
        if event is None:
            clear_focus()
            logger.info("sources: back to the whole library")
            return
        write_focus(event)
        logger.info("sources: showing only the event %r", event)

    # -------------------------------------------------------------- exclusions

    def excluded(self) -> frozenset[str]:
        """The events the owner has hidden; empty when nothing is hidden."""
        return read_excluded()

    def _excluded_list(self) -> list[dict[str, str]]:
        """The hidden events as the tab shows them, in name order."""
        return [{"name": name, "label": name or UNNAMED_LABEL} for name in sorted(read_excluded())]

    def hide(self, event: str) -> None:
        """Stop drawing ``event``; the frame goes on with the rest of the library.

        Persistent by design: the choice outlives a reboot, unlike the focus.
        Raises ``OSError`` when the list cannot be written -- a full or worn card
        is a real failure here, and the caller answers the phone with it.
        """
        add_exclusion(event)
        logger.info("sources: hiding the event %r", event)
        # a focus on the event that was just hidden is over -- the ordering
        # plugin would drop it on the next photo change, the tab reports it now
        if (focus := read_focus()) is not None and focus.event == event:
            clear_focus()

    def show(self, event: str) -> None:
        """Draw ``event`` again."""
        remove_exclusion(event)
        logger.info("sources: showing the event %r again", event)

    def index_path(self) -> Path:
        """Where the tab reads the index from (logged at start-up)."""
        return self._index


#: One row of the sources query: name, how much of the library, its date span.
Row = tuple[str, int, str | None, str | None]
#: One row of the events query: the above plus the comma-separated source(s).
EventRow = tuple[str, int, str | None, str | None, str | None]


def _event(row: EventRow) -> Event:
    name, count, oldest, newest, sources = row
    return Event(name=name, count=count, oldest=oldest, newest=newest, sources=sources or "")


def _source(row: Row) -> Source:
    name, count, oldest, newest = row
    return Source(name=name, count=count, oldest=oldest, newest=newest)


def _conversion(row: tuple, cutoff: str) -> dict[str, object]:
    """One progress row (name, total, converted, failed, updated) as the dict
    the page draws the bar from.

    ``queued``: photos are still pending (not converted *or* failed -- a
    failure is settled for the bar). True whether the watcher is at work on
    the group or has not reached it yet: the watcher converts newest first, so
    a newly added source of old photos (the 2027-01-02 Mamka share) waits in
    the queue a long time, and the page shows a dimmed bar instead of nothing.

    ``running``: pending *and* the group's most recent conversion record is
    fresh -- the watcher writes one per photo it passes, so a fresh record
    means it is at work on this group right now. A record older than the
    cutoff means the watcher stopped (or finished) a while ago.
    """
    _name, total, converted, failed, updated = row
    converted = int(converted or 0)
    failed = int(failed or 0)
    pending = total > converted + failed
    return {
        "total": int(total),
        "converted": converted,
        "failed": failed,
        "running": (pending and bool(updated) and str(updated) >= cutoff),
        "queued": pending,
    }


def _default_index() -> Path:
    return Path(os.environ.get(INDEX_ENV) or DEFAULT_INDEX)
