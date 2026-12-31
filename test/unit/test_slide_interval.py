"""A changed slide interval governs the photo on the display already.

The next change is planned as "one interval after the last one", so without the
restart a new interval would take effect only from the change *after* the next
one: the owner sets 2 seconds and keeps waiting for the old interval to run out.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from epiframe.service.timetable import Timetable

# aware: the timetable keeps its times as instants and reads them back as local
# times, so a naive instant would not compare equal to what comes back
LOCAL = datetime.now().astimezone().tzinfo
NOW = datetime(2026, 12, 29, 12, 0, 0, tzinfo=LOCAL)
LATER = NOW + timedelta(seconds=30)


@pytest.fixture
def timetable(tmp_path: Path) -> Timetable:
    instance = Timetable(tmp_path / "schedule.json")
    instance.load()
    return instance


def test_a_new_interval_restarts_the_dwell(timetable: Timetable) -> None:
    """The photo that is up gets the new interval from now on."""
    timetable.photo_changed(NOW, 300)  # shown with the old interval
    assert not timetable.dwell_if_changed(LATER, 300)  # nothing changed

    assert timetable.dwell_if_changed(LATER, 2)
    assert timetable.changed == LATER
    assert timetable.interval == 2


def test_an_unchanged_interval_writes_nothing(timetable: Timetable) -> None:
    """The dwell is not restarted on every check -- that would keep the photo
    on the display forever whenever the interval is short."""
    timetable.photo_changed(NOW, 300)
    timetable.dwell_if_changed(LATER, 300)
    path = timetable.path
    written = path.read_text()

    assert not timetable.dwell_if_changed(LATER + timedelta(seconds=1), 300)
    # the dwell still starts where the photo change put it
    assert timetable.changed == NOW
    assert path.read_text() == written


def test_without_a_photo_there_is_nothing_to_restart(timetable: Timetable) -> None:
    """A frame that shows no photo yet plans its first change anyway."""
    assert not timetable.dwell_if_changed(NOW, 2)
    assert timetable.changed is None


def test_shortening_and_lengthening_both_apply(timetable: Timetable) -> None:
    timetable.photo_changed(NOW, 300)
    timetable.dwell_if_changed(LATER, 2)
    assert timetable.changed == LATER

    timetable.dwell_if_changed(LATER + timedelta(seconds=5), 3600)
    assert timetable.changed == LATER + timedelta(seconds=5)
    assert timetable.interval == 3600


def test_the_interval_survives_a_restart(tmp_path: Path) -> None:
    """It is kept in the file, so a restart does not restart the dwell again."""
    path = tmp_path / "schedule.json"
    first = Timetable(path)
    first.load()
    first.photo_changed(NOW, 300)
    first.dwell_if_changed(LATER, 2)

    second = Timetable(path)
    second.load()
    assert second.interval == 2
    assert second.changed == LATER
    # the same interval again changes nothing
    assert not second.dwell_if_changed(LATER + timedelta(seconds=1), 2)


def test_an_old_file_without_an_interval_loads(tmp_path: Path) -> None:
    """A frame upgrading from a previous version has a file without the key.

    The dwell is restarted once (there is no recorded interval to compare with),
    and the next photo change records it, so it settles from then on.
    """
    path = tmp_path / "schedule.json"
    path.write_text(json.dumps({"changed": NOW.timestamp(), "held_until": None}))
    instance = Timetable(path)
    instance.load()
    assert instance.changed is not None
    assert instance.interval is None
    assert instance.dwell_if_changed(LATER, 300)
    assert not instance.dwell_if_changed(LATER, 300)
    # a photo change records the interval too
    instance.photo_changed(LATER + timedelta(seconds=1), 300)
    assert not instance.dwell_if_changed(LATER + timedelta(seconds=2), 300)


def test_a_damaged_file_still_loads_as_no_photo(tmp_path: Path) -> None:
    path = tmp_path / "schedule.json"
    path.write_text("not json")
    instance = Timetable(path)
    instance.load()
    assert instance.changed is None
    assert instance.interval is None


def test_a_hold_is_unaffected(timetable: Timetable) -> None:
    """The dwell restart must not release or extend a hold."""
    timetable.photo_changed(NOW, 300)
    timetable.hold(NOW + timedelta(hours=1))
    timetable.dwell_if_changed(LATER, 2)
    assert timetable.held(NOW + timedelta(seconds=1))
