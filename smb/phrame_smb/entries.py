"""The engine's ``extra_local_paths`` entries (``smb/phrame_smb/entries.py``).

A share becomes an indexed source through the engine's configuration. Since
engine patch ``0025-multiple-local-folders`` the engine reads
``extra_local_paths`` -- a list of ``path`` or ``path=label`` entries -- and
indexes **one source per folder**, each with its own name, its own scan state and
its own events. This module is the share side of that list: the label a share
gets, and how its entry joins and leaves.

Two facts about the engine's side decide the shape of everything here:

* ``ConfigBase.get()`` returns a ``STRING_LIST`` as the **raw comma-separated
  string**, not a list -- so the value is handled as text and split on ``,``
  here, exactly as ``epiframe.sources.local.local_folders`` splits it;
* a label the engine reserves for a source of its own -- ``Local``, ``Drive`` --
  must never be written. Two sources of one name share their scan state,
  overwrite each other's scan settings and remove each other's photos, so a
  share labelled ``Drive`` would have its photos deleted by Drive's next sync.
  The engine falls back to the whole path for such a name; :func:`label_for`
  never produces one.

The list itself is **not** written here: the engine owns its configuration file
and is the only process that may save it (an edit behind its back would be
rendered away by its next settings change). The web UI reads the current value
through the engine's REST API and appends or removes one entry there -- see
:mod:`webui.phrame_webui.shares`.
"""

from __future__ import annotations

import os

#: The source names the engine keeps for itself. A folder must not take one of
#: them: ``Local`` is the primary folder's name (an index written before there
#: were several folders keeps its photos under it) and ``Drive`` is Google
#: Drive's. Kept as literals -- importing them from the engine would pull the
#: Drive source's module graph into the web UI.
RESERVED_LABELS = frozenset({"Local", "Drive"})

#: ``STRING_LIST``'s delimiter, as declared in the engine's configuration.
SEPARATOR = ","


def parse(text: str | None) -> list[str]:
    """The entries of a raw ``extra_local_paths`` value, blanks dropped."""
    return [entry.strip() for entry in (text or "").split(SEPARATOR) if entry.strip()]


def path_of(entry: str) -> str:
    """The folder of one entry (``/mnt/nas=NAS`` -> ``/mnt/nas``)."""
    return entry.split("=", 1)[0].strip()


def label_of(entry: str) -> str:
    """The label of one entry, ``""`` when the entry carries none.

    The engine derives a missing label from the folder's own name; this only
    reads what the entry says.
    """
    _, _, label = entry.partition("=")
    return label.strip()


def label_for(name: str, mount_point: str) -> str:
    """The label a share called ``name`` gets at ``mount_point``.

    The share's name, unless the engine reserves it -- then the folder's own
    name, and if even that is reserved, the whole mount point (which cannot
    collide with anything: two shares never share a mount point).
    """
    for candidate in (name, os.path.basename(os.path.normpath(mount_point)), mount_point):
        if candidate and candidate not in RESERVED_LABELS:
            return candidate
    return mount_point


def entry_for(mount_point: str, label: str) -> str:
    """One ``path=label`` entry."""
    return f"{mount_point}={label}" if label else mount_point


def append(text: str | None, mount_point: str, label: str) -> str:
    """``text`` with ``mount_point`` added -- or moved to the end when it is
    already there, so adding a share twice does not duplicate it."""
    entry = entry_for(mount_point, label)
    kept = [item for item in parse(text) if path_of(item) != mount_point]
    return SEPARATOR.join([*kept, entry])


def without(text: str | None, mount_point: str) -> str:
    """``text`` with the entry of ``mount_point`` removed.

    Returns an empty string for the last entry: the caller must not write an
    empty value over a list the engine still expects (see the Drive folders,
    where an empty value is refused outright).
    """
    kept = [item for item in parse(text) if path_of(item) != mount_point]
    return SEPARATOR.join(kept)


def labels(text: str | None) -> list[str]:
    """The labels the entries carry, in order -- for a collision check."""
    return [label for entry in parse(text) if (label := label_of(entry))]
