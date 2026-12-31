"""Caption text construction (FR-5).

The caption reads ``<date> · <place> · <event>``; every part is optional and
simply drops out when unknown, so a photo with only a date shows just the date
and a photo with an event but no place shows ``<date> · <event>``. The date is
the Czech-style day (``format_day`` from :mod:`phrame_common.dates`).

Pure logic, no ``epiframe`` import.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from ..phrame_common.dates import format_day

SEPARATOR = " · "
# the hierarchical separator inside an event name: a "path"-depth event joins
# its folder levels with " - " (phrame_common.event), e.g. "Martin - ČR - Kunžak"
EVENT_LEVEL_SEPARATOR = " - "
ELLIPSIS = "…"


def event_levels(event: str) -> list[str]:
    """The hierarchical parts of an event name, outermost first.

    ``"Martin - ČR - Kunžak"`` becomes ``["Martin", "ČR", "Kunžak"]``; an event
    without the ``" - "`` separator is a single level.
    """
    return [
        part for part in (piece.strip() for piece in event.split(EVENT_LEVEL_SEPARATOR)) if part
    ]


def truncate_event(text: str, max_width: float, measure: Callable[[str], float]) -> str:
    """Shorten ``text`` so it fits ``max_width``, giving up parts gracefully.

    ``measure`` renders a string's width (the caller supplies the font
    metrics, so this stays pure and unit-testable). What is dropped, in order:

    1. a multi-level event (``"A - B - C"``) loses whole trailing levels;
    2. a single level loses whole trailing words;
    3. a lone word loses trailing letters and gains an ellipsis.

    The first candidate that fits wins; ``""`` means not even an ellipsis fits.
    """
    if measure(text) <= max_width:
        return text
    levels = event_levels(text)
    if len(levels) > 1:
        for keep in range(len(levels) - 1, 0, -1):
            candidate = EVENT_LEVEL_SEPARATOR.join(levels[:keep])
            if measure(candidate) <= max_width:
                return candidate
        text = levels[0]  # even the outermost level overflows: fall to words
    words = text.split(" ")
    if len(words) > 1:
        for keep in range(len(words) - 1, 0, -1):
            candidate = " ".join(words[:keep])
            if measure(candidate) <= max_width:
                return candidate
        text = words[0]
    if measure(ELLIPSIS) > max_width:
        return ""
    for length in range(len(text), 0, -1):
        candidate = text[:length] + ELLIPSIS
        if measure(candidate) <= max_width:
            return candidate
    return ""


def caption_parts(taken: datetime | None, place: str | None, event: str | None) -> list[str]:
    """The caption parts that are present, in display order."""
    parts: list[str] = []
    if taken is not None:
        parts.append(format_day(taken))
    if place and place.strip():
        parts.append(place.strip())
    if event and event.strip():
        parts.append(event.strip())
    return parts


def caption_text(taken: datetime | None, place: str | None, event: str | None) -> str:
    """The caption string; empty when nothing is known about the photo."""
    return SEPARATOR.join(caption_parts(taken, place, event))


def wrap(text: str, max_chars: int, *, separator: str = SEPARATOR) -> list[str]:
    """Fold ``text`` onto at most two lines, breaking on the separator.

    A caption that does not fit the panel width is folded after the date (the
    first separator), never inside a word, so ``A · B · C`` becomes
    ``[A · B, C]`` or stays on one line when it fits.
    """
    if max_chars <= 0 or len(text) <= max_chars:
        return [text]
    parts = text.split(separator)
    if len(parts) < 2:
        return [text]
    # keep as many leading parts as fit on the first line
    first: list[str] = []
    used = 0
    for part in parts[:-1]:
        extra = len(part) + (len(separator) if first else 0)
        if used + extra > max_chars and first:
            break
        first.append(part)
        used += extra
    if not first:  # even the first part is too long: keep it alone
        return [text]
    line_one = separator.join(first)
    line_two = separator.join(parts[len(first) :])
    return [line_one, line_two]
