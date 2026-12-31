"""Event grouping derived from the folder structure.

The single source of truth for what an "event" is, shared by
``phrame_captions`` (the caption text) and ``phrame_ordering`` (the batches,
ADR 0013) so a caption and a batch always agree. Photos with no derivable
event fall back to a ``(source, top-level folder)`` bucket, keeping their
chronology intact.

Pure logic, no ``epiframe`` import.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePath

# depth of the event folder: "path", "last" or a positive 1-based level
Depth = int | str


@dataclass(frozen=True)
class EventRules:
    """How an event name is derived from a photo's folder path.

    ``ignore``
        Folder names never treated as the event (compared case-insensitively);
        generic containers like ``DCIM``, ``photos`` or the SMB share root.
    ``depth``
        How the remaining folders form the event: ``"path"`` (all of them,
        outermost first, joined with ``" - "`` -- e.g. ``Martin - Slovensko``),
        ``"last"`` (the deepest non-ignored folder) or a positive 1-based
        level counted from the top (falling back to the last folder when the
        path is shallower).
    ``overrides``
        Exact folder name -> event name, checked deepest-first before
        ``ignore``; for folders that are not named after their event.
    """

    ignore: frozenset[str] = frozenset()
    depth: Depth = "last"
    overrides: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        valid = self.depth in ("last", "path") or (isinstance(self.depth, int) and self.depth >= 1)
        if not valid:
            raise ValueError(f"Invalid event depth: {self.depth!r}")


def rules_from_config(ignore: str, depth: str, overrides: str) -> EventRules:
    """Build :class:`EventRules` from the plugin's config strings.

    ``ignore`` is a comma-separated list of folder names; ``depth`` is
    ``"path"``, ``"last"`` or a positive integer; ``overrides`` is a
    comma-separated list of ``Folder=Event Name`` pairs.
    """
    ignored = frozenset(name.strip().lower() for name in ignore.split(",") if name.strip())
    depth_value: Depth = "last"
    if depth == "path":
        depth_value = "path"
    elif depth and depth != "last":
        depth_value = int(depth)  # ValueError on garbage, reported by the config
    names: dict[str, str] = {}
    for pair in overrides.split(","):
        if not pair.strip():
            continue
        folder, _, event = pair.partition("=")
        if folder.strip() and event.strip():
            names[folder.strip()] = event.strip()
    return EventRules(ignore=ignored, depth=depth_value, overrides=names)


def check_depth(value: str) -> None:
    """A config validator: ``event_depth`` is ``path``, ``last`` or an integer."""
    if value and value not in ("last", "path"):
        int(value)  # a ValueError becomes a configuration error


def event_from_path(photo_id: str, rules: EventRules) -> str | None:
    """The event name of a photo whose ``id`` is its (relative) path.

    ``None`` when no folder of the path can carry an event (the caller uses
    :func:`fallback_event`).
    """
    segments = _folder_segments(photo_id)
    for segment in reversed(segments):
        if segment in rules.overrides:
            return rules.overrides[segment]
    meaningful = [segment for segment in segments if segment.lower() not in rules.ignore]
    if not meaningful:
        return None
    if rules.depth == "path":
        return " - ".join(meaningful)
    if rules.depth == "last":
        return meaningful[-1]
    level = int(rules.depth) - 1
    if level < len(meaningful):
        return meaningful[level]
    return meaningful[-1]


def relative_to_root(photo_id: str, root: str | None) -> str:
    """``photo_id`` relative to the folder its source indexes.

    A local photo's id is its full path (the engine's local source ids are the
    paths as configured), so the folders above the configured root -- ``home``,
    the user name -- would otherwise be mistaken for event folders. Stripping
    the root makes the event the photo's folders below it; a photo at the root
    carries no event at all. A ``None`` (or non-matching) root leaves the id
    untouched, so remote sources are unaffected.
    """
    if root:
        prefix = root.rstrip("/") + "/"
        if photo_id.startswith(prefix):
            return photo_id[len(prefix) :]
    return photo_id


def fallback_event(photo_id: str, source: str) -> str:
    """The ``(source, top-level folder)`` bucket of a photo without an event."""
    segments = _folder_segments(photo_id)
    if segments:
        return f"{source}/{segments[0]}"
    return source


def derive_event(photo_id: str, rules: EventRules, local_root: str | None) -> str | None:
    """The event of a photo from its id, or ``None`` when it has none.

    The folders below the source's root form the event. A photo sitting at the
    root, or an id carrying no folders at all (a remote file id), has no event
    -- ``None``. This is the one derivation the ``sync_events`` hook (which
    stores it in ``photos.event``) and the ordering policy (which groups by it)
    share, so the stored column and the live grouping always agree.
    """
    return event_from_path(relative_to_root(photo_id, local_root), rules)


def _folder_segments(photo_id: str) -> tuple[str, ...]:
    """The folder names of a path, outermost first, without the file name."""
    path = PurePath(photo_id)
    if not path.parts:
        return ()
    return tuple(part for part in path.parts[:-1] if part not in (".", "/"))
