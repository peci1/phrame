"""Which folder each local source reads from.

A local photo's id is its full path, so a plugin that derives an event or strips
a root has to know *which* folder a source reads: the folders above the root
(``home``, the user name) would otherwise be mistaken for event folders, and the
photos of a second folder derived against the first one's root lose their event.

The engine used to have exactly one local folder, so the plugins could ask for
``local_path`` and compare the source name with ``Local``. Engine patch
``0025-multiple-local-folders`` gives every folder of ``extra_local_paths`` its
own source -- its own name, its own scan state, its own events -- so the answer
is now a mapping, and this module is the one place that builds it.

The rules live in the engine, not here: what a ``path=label`` entry means, that
the primary folder keeps the name ``Local`` (so an index written before there
were several folders keeps its photos), and that a blank or repeated folder is
skipped, are all decided by :func:`epiframe.sources.local.local_folders`. This
module turns that list into the mapping the plugins ask, so the rule is written
once and the two plugins cannot disagree about it.
"""

from __future__ import annotations

from collections.abc import Mapping

from epiframe.config.property import ValueSource
from epiframe.sources.local import local_folders


def local_roots(config: ValueSource) -> dict[str, str]:
    """Every local folder the engine indexes, keyed by its source name.

    ``{"Local": "/home/pi/photos-orig", "NAS": "/mnt/nas"}`` on a frame with one
    extra folder. A source the engine does not index from a folder -- Google
    Drive -- is simply absent, which is how the callers tell the two apart.
    """
    return dict(local_folders(config))


def root_of(roots: Mapping[str, str], source: str) -> str | None:
    """The folder ``source`` reads, or ``None`` when it does not read one.

    ``None`` is also the test for "local at all": a Drive photo carries a remote
    id with no folder to strip, while an SMB share *is* a local folder once it
    is mounted and configured (patch 0025), so both plugins ask this one
    question and get the same answer.
    """
    return roots.get(source)
