"""EXIF date parsing and the FR-5 precedence chain (``phrame_common/dates.py``)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from plugins.phrame_common.dates import (
    clamp_future,
    format_day,
    parse_exif_datetime,
    taken_date,
)


class TestParseExifDatetime:
    def test_exif_format(self) -> None:
        assert parse_exif_datetime("2026:07:12 14:30:00") == datetime(2026, 7, 12, 14, 30)

    def test_iso_format(self) -> None:
        assert parse_exif_datetime("2026-07-12 14:30:00") == datetime(2026, 7, 12, 14, 30)

    def test_date_only(self) -> None:
        assert parse_exif_datetime("2026-07-12") == datetime(2026, 7, 12)

    @pytest.mark.parametrize("text", [None, "", "   ", "not a date", "\x00\x00"])
    def test_absent_or_garbage_is_none(self, text: str | None) -> None:
        assert parse_exif_datetime(text) is None

    def test_strips_nul_padding(self) -> None:
        assert parse_exif_datetime("2026:07:12 14:30:00\x00\x00") == datetime(2026, 7, 12, 14, 30)


class TestClampFuture:
    def test_far_future_clamped_to_now(self) -> None:
        now = datetime(2026, 12, 25, 12, 0)
        assert clamp_future(now + timedelta(days=2), now) == now

    def test_near_future_kept(self) -> None:
        now = datetime(2026, 12, 25, 12, 0)
        value = now + timedelta(hours=1)
        assert clamp_future(value, now) == value

    def test_past_kept(self) -> None:
        now = datetime(2026, 12, 25, 12, 0)
        value = now - timedelta(days=365)
        assert clamp_future(value, now) == value


class TestTakenDate:
    def test_first_present_wins(self) -> None:
        original = datetime(2020, 1, 1)
        digitized = datetime(2021, 1, 1)
        created = datetime(2022, 1, 1)
        mtime = datetime(2023, 1, 1)
        assert (
            taken_date(
                exif_original=original,
                exif_datetime=digitized,
                remote_created=created,
                mtime=mtime,
            )
            == original
        )
        assert taken_date(exif_datetime=digitized, remote_created=created, mtime=mtime) == digitized
        assert taken_date(remote_created=created, mtime=mtime) == created
        assert taken_date(mtime=mtime) == mtime

    def test_no_date_raises(self) -> None:
        with pytest.raises(ValueError):
            taken_date()


def test_format_day_is_czech_style() -> None:
    assert format_day(datetime(2026, 7, 12, 14, 30)) == "12. 7. 2026"
