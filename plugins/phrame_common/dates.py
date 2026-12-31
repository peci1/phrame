"""Photo date parsing and the FR-5 precedence chain.

Date precedence (``docs/requirements.md`` FR-5): EXIF ``DateTimeOriginal`` ->
EXIF ``DateTime`` -> Drive ``createdTime``/``modifiedTime`` -> file mtime.
The first present value wins; a date implausibly far in the future (a wrong
camera clock) is clamped to *now* before the date is used for grouping or
ordering.

Pure logic, no ``epiframe`` import.
"""

from __future__ import annotations

from datetime import datetime, timedelta

# EXIF stores dates as "YYYY:MM:DD HH:MM:SS"; the other formats appear in
# sidecars and some tools rewrite them.
EXIF_FORMATS = (
    "%Y:%m:%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y:%m:%d %H:%M",
    "%Y-%m-%d %H:%M",
    "%Y:%m:%d",
    "%Y-%m-%d",
)

# a date further in the future than this is a wrong camera clock, not news
MAX_FUTURE_SKEW = timedelta(days=1)


def parse_exif_datetime(text: str | None) -> datetime | None:
    """Parse an EXIF-style date string; ``None`` when absent or unparseable."""
    if not text:
        return None
    cleaned = text.strip().strip("\x00").strip()
    if not cleaned:
        return None
    for fmt in EXIF_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    return None


def clamp_future(value: datetime, now: datetime) -> datetime:
    """Clamp a date more than :data:`MAX_FUTURE_SKEW` in the future to *now*."""
    if value - now > MAX_FUTURE_SKEW:
        return now
    return value


def taken_date(
    *,
    exif_original: datetime | None = None,
    exif_datetime: datetime | None = None,
    remote_created: datetime | None = None,
    mtime: datetime | None = None,
) -> datetime:
    """The FR-5 chain: the first present date, wins.

    Raises :class:`ValueError` when no date is available at all — callers that
    can face that case check the values themselves first.
    """
    for value in (exif_original, exif_datetime, remote_created, mtime):
        if value is not None:
            return value
    raise ValueError("No date available for the photo")


def format_day(month_day_year: datetime) -> str:
    """A caption date like ``12. 7. 2026`` (no leading zeros, Czech style)."""
    return f"{month_day_year.day}. {month_day_year.month}. {month_day_year.year}"
