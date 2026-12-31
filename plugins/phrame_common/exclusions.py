"""The excluded events: "never show this event again".

Hiding an event on the Sources tab is a *curation* decision, not a visit, so it
is stored apart from the focus of :mod:`.focus` and lasts as long as the frame:

===================  ============================  ==============================
                     the focus (``.focus``)        an exclusion (this module)
===================  ============================  ==============================
what it says         "show only this event now"    "never draw this event"
where it lives       ``/run`` (tmpfs)              ``/var/lib/phrame``
how long             until it runs out or reboot   until the owner undoes it
shape                one event at a time           the whole set
===================  ============================  ==============================

One small JSON file, read on every photo change and written only when the owner
changes the list::

    {"events": ["Bartošovi", "Martin - ČR"]}

It is the one new persistent write this feature adds, and it earns its place in
ADR 0018's budget: one small file, written when the choice changes and not
between those times.

The empty string is an excludable name like any other -- the photos whose folder
gives no event (at a folder's root, or a remote id) group under it and the UI
labels them ``(bez názvu)``.

Two rules keep the frame from going blank:

* a file that is missing, empty or garbled means **nothing is excluded** -- a
  curation list that cannot be read must not stop the slideshow;
* excluding *every* event is refused: :func:`excluded_candidates` logs it and
  hands back an empty set, so the frame carries on showing the whole library.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable
from pathlib import Path

logger = logging.getLogger(__name__)

#: Where the list lives: the frame's own state directory, on the SD card, so the
#: choice survives a reboot (unlike the momentary focus).
DEFAULT_EXCLUSIONS_FILE = Path("/var/lib/phrame/excluded-events.json")
EXCLUSIONS_FILE_ENV = "PHRAME_EXCLUDED_EVENTS"


def exclusions_file() -> Path:
    """The exclusion list, overridable for tests (``PHRAME_EXCLUDED_EVENTS``)."""
    return Path(os.environ.get(EXCLUSIONS_FILE_ENV) or DEFAULT_EXCLUSIONS_FILE)


def read_excluded(path: Path | None = None) -> frozenset[str]:
    """The excluded events; a list that cannot be read excludes nothing.

    Never raises: the ordering plugin reads this on every photo change, and a
    hand-edited or half-written file must degrade to the whole library rather
    than stop the slideshow.
    """
    target = path or exclusions_file()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return frozenset()
    except (OSError, ValueError) as error:
        logger.info("ignoring an unreadable exclusion list %s: %s", target, error)
        return frozenset()
    if not isinstance(data, dict):
        logger.info("ignoring a malformed exclusion list %s", target)
        return frozenset()
    events = data.get("events")
    if not isinstance(events, list) or not all(isinstance(event, str) for event in events):
        logger.info("ignoring an exclusion list without a list of names: %s", target)
        return frozenset()
    return frozenset(events)


def add_exclusion(event: str, path: Path | None = None) -> frozenset[str]:
    """Stop drawing ``event``; returns the whole list afterwards."""
    excluded = read_excluded(path)
    if event in excluded:
        return excluded
    updated = excluded | {event}
    _write(updated, path)
    return updated


def remove_exclusion(event: str, path: Path | None = None) -> frozenset[str]:
    """Show ``event`` again; returns the whole list afterwards."""
    excluded = read_excluded(path)
    if event not in excluded:
        return excluded
    remaining = excluded - {event}
    if remaining:
        _write(remaining, path)
    else:
        # the last one shown: leave no empty list behind for the frame to read
        target = path or exclusions_file()
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        except OSError as error:
            logger.info("could not remove the exclusion list %s: %s", target, error)
    return remaining


def excluded_candidates(available: Iterable[str], path: Path | None = None) -> frozenset[str]:
    """The excluded events that are actually in ``available``.

    The exclusion list outlives the library it was written against: a folder
    renamed or a source disconnected removes names the list still holds, and
    those must not count as "everything excluded".

    Excluding *everything* would blank the frame, so it is refused: the whole
    selection is logged as excluded and nothing is dropped (FR-B).
    """
    excluded = read_excluded(path)
    if not excluded:
        return frozenset()
    names = set(available)
    dropped = frozenset(event for event in excluded if event in names)
    if not dropped:
        return frozenset()
    if len(dropped) == len(names):
        logger.warning(
            "every event is excluded (%d of %d); showing the whole library instead",
            len(dropped),
            len(names),
        )
        return frozenset()
    return dropped


def _write(events: frozenset[str], path: Path | None = None) -> None:
    """Store ``events``, atomically and sorted, so the file reads well."""
    target = path or exclusions_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"events": sorted(events)}, ensure_ascii=False)
    # temp file + rename, so a reader (every photo change) never sees a half
    # file; UTF-8 rather than escaped code points, so the owner can read it
    # over ssh with Czech names in it
    temporary = target.with_suffix(".tmp")
    temporary.write_text(payload, encoding="utf-8")
    temporary.replace(target)
