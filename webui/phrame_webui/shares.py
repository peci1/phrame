"""Adding and removing what feeds the frame, from the phone.

Three kinds of source can be added from the Sources tab, and none of them is the
engine's business -- the engine only ever reads folder lists out of its own
configuration:

* **an SMB/NAS share** -- mounting one needs root, so the work goes to the
  ``phrame-smb`` root helper through the same narrow sudoers rule as
  ``phrame-wifi`` (the password on stdin, never on a command line), and the
  mount point is then appended to the engine's ``extra_local_paths`` so the
  share becomes a source of its own with its own events;
* **a plain local folder** -- a folder already on the frame (say, on a USB
  disk): nothing to install, only a ``path`` (or ``path=label``) entry appended
  to the engine's ``extra_local_paths``, and removable again from here;
* **a Google Drive folder** -- nothing to install, only a folder id or a link in
  the engine's ``drive_folders``.

The first two end in the same place: one entry of ``extra_local_paths``. What
tells them apart on the Sources tab is the frame itself -- a share's
installation left a systemd ``.mount`` unit behind, a plain folder has no unit
(``smb.phrame_smb.install`` is the only writer of those units).

All of them end in the same place: one entry of a configuration list. That is
why this module never writes a configuration file. The engine owns it, renders
it from its own template on every save and keeps a cached copy in the running
process (engine patch 0017), so a write behind its back would be either
clobbered or invisible. The settings REST seam the slide interval already uses
is the way in: read the current value, change one entry, write it back.

The share half is two steps, and the order matters. A mount point the engine does
not know about is a share the owner can see nowhere -- it is not in the Sources
tab, so there is no button to remove it with. A settings write that fails after a
successful install therefore **rolls the share back**: the helper unmounts and
uninstalls what it just installed, and the frame is left exactly as it was. After
a *removal* the same failure is only a warning -- the share is gone either way,
and mounting it again to keep a list tidy would be worse than a stale entry the
engine reports as an unavailable folder. A removal also forgets the source in
the engine's photo index and takes away its converted photos (see
:meth:`Shares._forget_source`): the Sources tab lists every source the index
holds, so a removed share whose indexed photos were kept would stay on screen
forever, and the pre-convert cache it filled would go on eating the SD card.

Drive needs no such care, because a folder is a plain list entry. But the engine
refuses an **empty** folder list -- a required entry that became empty comes back
as "drive_folders configuration entry is missing!" -- so removing the last folder
has to turn Drive off in the same change: the engine sets every value and checks
them all afterwards, an entry becoming empty keeps its dependency, and an
inactive entry is not checked, so ``{"drive_folders": "", "use_drive": 0}`` in one
PATCH is accepted where the empty list alone is a 400.

Nothing here imports the engine: ``epiframe.sources.drive`` pulls in ``requests``
and the Google client libraries at module level, and the web UI is a separate
service with its own dependencies. The ``Local``/``Drive`` source names are
therefore literals, as :mod:`smb.phrame_smb.entries` documents, and the engine
stays the authority on what a folder id or a link may look like -- a wrong one
comes back as a 400 with its own message and saves nothing.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, Protocol

from smb.phrame_smb import entries
from smb.phrame_smb.install import UNIT_DIR
from smb.phrame_smb.unit import unit_name_stem
from webui.phrame_webui.sources import BUSY_TIMEOUT_SECONDS, _default_index

logger = logging.getLogger(__name__)

#: The root helper (``deploy/device/phrame-smb``, installed by ``setup.sh``),
#: overridable for tests the way the photo index and the focus files are.
SMB_HELPER = "/usr/local/bin/phrame-smb"
SMB_HELPER_ENV = "PHRAME_SMB_HELPER"

#: The engine's configuration entries this module writes. ``extra_local_paths``
#: is where a share becomes a source of its own (engine patch 0025); the Drive
#: pair is the folder list and the switch that uses it.
EXTRA_LOCAL_PATHS = "extra_local_paths"
DRIVE_FOLDERS = "drive_folders"
USE_DRIVE = "use_drive"
#: The engine's setting pointing at the service-account key file. Its
#: ``client_email`` is the address photo folders have to be shared with (see
#: :func:`drive_account_email`); the key itself never leaves the file.
DRIVE_KEY_FILE = "drive_key_file"

#: Where a share is mounted when the phone does not say: one folder per share
#: under the frame's own mount directory, so two shares cannot land on one path
#: and the systemd unit's name stays readable.
MOUNT_ROOT = "/mnt/phrame"

#: A switch as the configuration file holds it. The engine normalises on/off,
#: yes/no and true/false when it saves, but a hand-edited file may still carry a
#: word, so the tab reads it the same way.
OFF = frozenset({"", "0", "off", "no", "false", "none"})

#: What a ``STRING_LIST`` entry never contains: a comma is the delimiter, and a
#: line break would end the entry in the configuration file.
FOLDER_FORBIDDEN = (",", "\r", "\n")

#: What a plain local folder's path never contains: the list delimiters above,
#: plus the ``=`` that separates the path from its label -- one in the path
#: would be read as a label and silently rename the source.
LOCAL_FORBIDDEN = FOLDER_FORBIDDEN + ("=",)

#: The fields of one share as the Sources tab sends them. The password is not
#: among them -- it goes to the helper on stdin.
SHARE_FIELDS = ("name", "host", "share", "user", "domain")

#: The engine's index tables that hold a source's rows -- the same three the
#: engine's own ``PhotoIndex.keep_sources`` prunes. A removal forgets them for
#: the removed source so the Sources tab (which lists every indexed source) and
#: the Events tab (grouped from the same rows) drop it at once. The source's
#: ``conversion_status`` records go with them in the same write.
INDEX_TABLES = ("photos", "source_state", "listing")

#: The pre-convert cache directory overridable for tests; by default it is
#: ``preconvert`` beside the photo index (see :func:`_default_cache_dir`).
PRECONVERT_ENV = "PHRAME_PRECONVERT_DIR"

# The runner seam: the argv and what to feed the helper's stdin (empty for the
# commands that need no password). The same shape as ``webui.phrame_webui.wifi``,
# so the whole class is unit-tested on the host with recorded argv.
HelperRunner = Callable[[list[str], str], "subprocess.CompletedProcess[str]"]


def default_helper_runner(argv: list[str], password: str) -> subprocess.CompletedProcess[str]:
    """Run the helper with ``password`` on its stdin.

    ``sudo -n`` and not ``sudo``: this process has no terminal to answer a prompt
    with, so a sudoers entry that does not cover the helper has to fail here
    rather than hang the phone's request.
    """
    return subprocess.run(argv, input=password, capture_output=True, text=True, check=False)


def helper_path() -> str:
    """Where the root helper is (``PHRAME_SMB_HELPER`` overrides it for tests)."""
    return os.environ.get(SMB_HELPER_ENV) or SMB_HELPER


def default_mount_point(name: str) -> str:
    """Where a share called ``name`` is mounted when the phone does not say."""
    return f"{MOUNT_ROOT}/{name.strip().strip('/')}"


def checked_mount_point(requested: str, name: str) -> str:
    """Where to mount this share: the owner's choice, inside the frame's directory.

    The mount point reaches a root-run helper, which writes a systemd unit for
    it, so an unrestricted value would let anyone on the LAN -- the web UI has no
    login -- mount a share of their own over ``/etc`` or over the engine's own
    files and shadow them with content they choose. ``ShareConfig`` keeps the
    value a safe *path*; this keeps it inside :data:`MOUNT_ROOT`, which is all a
    share ever needs. An operator who wants another place still writes the
    configuration by hand (ADR 0015), which is the path that does not go through
    an unauthenticated request.
    """
    point = (requested or "").strip() or default_mount_point(name)
    if point != MOUNT_ROOT and not point.startswith(f"{MOUNT_ROOT}/"):
        raise ShareError(
            f"the mount point has to be under {MOUNT_ROOT}: {point!r} "
            f"(leave it empty to use {default_mount_point(name)})"
        )
    return point


def _is_on(text: str) -> bool:
    """Whether a configuration switch reads as on."""
    return text.strip().lower() not in OFF


def _unit_what(unit_text: str) -> str:
    """The ``What=`` value of a ``.mount`` unit: the remote CIFS source.

    The unit is the authoritative record of where a share's photos come from
    (``//host/share``), so the Sources tab shows that instead of the local
    mount point. ``ShareConfig`` keeps the value free of leading/trailing
    spaces, so trimming the line is safe; a unit without a ``What=`` line (it
    should not exist, but a hand-edited one might) reads as no remote.
    """
    for line in unit_text.splitlines():
        if line.startswith("What="):
            return line[len("What=") :].strip()
    return ""


def drive_account_email(settings: SourceSettings) -> str | None:
    """The service-account address photo folders have to be shared with.

    The owner shares a Drive folder with the account the frame signs in as, so
    the Sources tab shows that address next to the add-folder form. It is an
    identity, not a secret -- the private key inside the same file is the
    secret and never leaves it. Read the file the engine's ``drive_key_file``
    setting points at; a frame without a readable key (Drive off, or a key the
    web UI's user cannot read) has no address to show, and the tab says so
    instead of guessing.
    """
    try:
        path = settings.setting(DRIVE_KEY_FILE).strip()
        if not path:
            return None
        with open(path, encoding="utf-8") as handle:
            email = json.load(handle).get("client_email", "")
    except (OSError, RuntimeError, ValueError, AttributeError, TypeError):
        return None
    return str(email).strip() or None


class ShareError(RuntimeError):
    """A source could not be added or removed, and the frame is unchanged."""


class SourceSettings(Protocol):
    """The part of the engine's REST client this module needs.

    :class:`webui.phrame_webui.engine.EngineClient` satisfies it structurally; a
    test can too, which is the only reason the collaborator is injected rather
    than built here.
    """

    def setting(self, name: str) -> str: ...

    def set_settings(self, values: dict[str, Any]) -> None: ...


class Shares:
    """The sources the phone can add and remove."""

    def __init__(
        self,
        settings: SourceSettings,
        *,
        helper: str | None = None,
        runner: HelperRunner = default_helper_runner,
        uid: int | None = None,
        gid: int | None = None,
        unit_dir: Path | None = None,
        index: str | Path | None = None,
        cache: str | Path | None = None,
    ) -> None:
        self._settings = settings
        self._helper = helper or helper_path()
        self._run = runner
        # the engine's photo index: removing a source forgets its indexed rows
        # there too (see ``_forget_source``), the same file the Sources tab
        # reads (``PHRAME_PHOTO_INDEX``, else the engine's data dir)
        self._index = Path(index) if index is not None else _default_index()
        # where the pre-convert watcher keeps the converted display files: a
        # removed source takes its folder here with it (see ``_forget_source``)
        self._cache = Path(cache) if cache is not None else _default_cache_dir(self._index)
        # where systemd keeps the units the share helper installed; the only
        # thing that tells a configured ``extra_local_paths`` entry being a
        # share from one being a plain folder (overridable for tests)
        self._unit_dir = Path(unit_dir) if unit_dir is not None else UNIT_DIR
        # who owns the mounted files. The web UI runs as ``phrame``, the user the
        # engine runs as and the user that reads the photos, so a share mounted
        # for anyone else would be readable by the frame and by nobody who draws
        # it -- the mount options take the ids rather than a name because the
        # helper runs as root and the files must be usable by this user only.
        self._uid = os.getuid() if uid is None else uid
        self._gid = os.getgid() if gid is None else gid

    # -- what is configured ---------------------------------------------------

    def overview(self) -> dict[str, object]:
        """The configured shares and Drive folders, as the Sources tab shows them.

        Never raises. Like :meth:`~.sources.Sources.overview`, a frame whose
        engine is restarting must leave the tab usable -- the events come from the
        photo index and the configured folders from the engine, and one being
        unreachable is not a reason to blank the other.
        """
        try:
            # both lists are ``STRING_LIST`` values, so both arrive as the raw
            # comma-separated text the configuration file holds
            local = entries.parse(self._settings.setting(EXTRA_LOCAL_PATHS))
            shares, folders = self._local_rows(local)
            drive_folders = entries.parse(self._settings.setting(DRIVE_FOLDERS))
            drive = _is_on(self._settings.setting(USE_DRIVE))
        except (OSError, RuntimeError) as error:
            logger.info("cannot read the configured sources: %s", error)
            return {
                "shares": [],
                "local_folders": [],
                "drive_folders": [],
                "drive": False,
                "drive_account": None,
                "error": str(error),
            }
        return {
            "shares": shares,
            "local_folders": folders,
            "drive": drive,
            "drive_folders": drive_folders,
            # the address folders have to be shared with (the add-folder form's
            # docs snippet); None when the frame has no readable key
            "drive_account": drive_account_email(self._settings),
        }

    def _local_rows(
        self, paths: list[str]
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        """The configured ``extra_local_paths`` split into shares and folders.

        The list holds both kinds and tells them apart by nothing but the path,
        so the frame itself decides: a share was installed by ``phrame-smb``,
        which left a systemd ``.mount`` unit for its mount point behind -- the
        only writer of those units is the helper, so a unit means a share, and
        no unit means a plain folder that happens to live on the frame.

        A share row carries ``mounted``, asked of the filesystem and not
        remembered: a NAS that is down is exactly what the owner wants to see
        here, and the engine reports an unreachable folder as unavailable rather
        than hanging on it. A folder row carries ``exists`` for the same reason:
        a folder on a disk that is not plugged in is not an error, just not
        indexable yet.
        """
        shares: list[dict[str, object]] = []
        folders: list[dict[str, object]] = []
        for entry in paths:
            path = entries.path_of(entry)
            label = entries.label_of(entry)
            # the label is the name the owner gave; an entry written by hand has
            # none, and the folder's own name is the best guess -- the same
            # derivation the engine makes for an unlabelled entry
            row: dict[str, object] = {"name": label or os.path.basename(path) or path}
            unit = self._mount_unit(path)
            if unit is not None:
                shares.append(
                    {
                        **row,
                        "mount_point": path,
                        "mounted": os.path.ismount(path),
                        # the remote share (the unit's ``What=``): what the tab
                        # shows instead of the local mount point, which says
                        # nothing about where the photos come from
                        "remote": _unit_what(unit),
                    }
                )
            else:
                folders.append({**row, "path": path, "exists": os.path.isdir(path)})
        return shares, folders

    def _mount_unit(self, path: str) -> str | None:
        """The installed ``.mount`` unit text for ``path``, or ``None``.

        The unit's name is the mount point the way systemd spells it (see
        :func:`smb.phrame_smb.unit.unit_name_stem`); a stale unit of a share
        that was removed by hand still reads as a share, which is the safe side
        to err on -- the share's own removal route uninstalls what is there.
        Only the helper writes these units, so a unit's presence is what makes a
        configured folder a share, and its ``What=`` line is the remote CIFS
        source :func:`_unit_what` reads.
        """
        try:
            return (self._unit_dir / f"{unit_name_stem(path)}.mount").read_text(encoding="utf-8")
        except OSError:
            return None

    # -- plain local folders ---------------------------------------------------

    def add_local_folder(self, path: str, name: str = "") -> dict[str, object]:
        """Index one more folder that already lives on the frame.

        Nothing to install -- a folder on the frame (say, on a USB disk) is a
        plain ``path`` entry of ``extra_local_paths``, optionally labelled
        ``path=label``; the engine picks it up on its next sync like any other
        folder. Whether the folder exists is *not* checked: a folder that is not
        there yet is reported unavailable by the engine and shows up once it is,
        and the Sources tab says so (``exists``).
        """
        target = _clean_local_path(path)
        label = _clean_label(name)
        current = self._settings.setting(EXTRA_LOCAL_PATHS)
        if target in (entries.path_of(entry) for entry in entries.parse(current)):
            return {"ok": True, "path": target, "exists": os.path.isdir(target), "unchanged": True}
        self._settings.set_settings({EXTRA_LOCAL_PATHS: entries.append(current, target, label)})
        logger.info("local folder %s added%s", target, f" as {label!r}" if label else "")
        return {"ok": True, "path": target, "exists": os.path.isdir(target)}

    def remove_local_folder(self, path: str) -> dict[str, object]:
        """Stop indexing ``path``; the files themselves are never touched.

        The emptied list is fine to write: unlike ``drive_folders`` (a required
        entry the engine refuses empty), ``extra_local_paths`` is optional
        (``not_empty=False``), so removing the last folder needs no companion
        switch. A share is *not* removable here -- its own route uninstalls the
        units the helper left behind. The source the engine indexed the folder
        under is forgotten in the photo index as well (``_forget_source``), or
        the Sources tab would keep listing a folder that is no longer read.
        """
        target = _clean_local_path(path)
        current = self._settings.setting(EXTRA_LOCAL_PATHS)
        listed = entries.parse(current)
        kept = [entry for entry in listed if entries.path_of(entry) != target]
        if len(kept) == len(listed):
            return {"ok": True, "path": target, "folders": kept, "unchanged": True}
        self._settings.set_settings({EXTRA_LOCAL_PATHS: entries.SEPARATOR.join(kept)})
        for entry in listed:
            if entries.path_of(entry) == target:
                self._forget_source(_source_name(entry))
        logger.info("local folder %s removed from the list", target)
        return {"ok": True, "path": target, "folders": kept}

    # -- NAS shares ------------------------------------------------------------

    def add_share(self, share: Mapping[str, str], password: str = "") -> dict[str, object]:
        """Mount ``share`` and make it a source of the frame.

        ``share`` carries the fields of one share -- ``name``, ``host``,
        ``share``, ``mount_point`` (optional; it defaults to ``/mnt/phrame`` plus
        the name), ``user`` and ``domain`` -- as the Sources tab sends them;
        :class:`~smb.phrame_smb.config.ShareConfig` says whether they are
        complete and safe, and the helper reports a refusal as JSON. The password
        is not one of them: it travels on the helper's stdin, never in an argv.

        Two steps, and the second is the one that makes the share visible: after
        the install its ``mount_point=label`` entry is appended to the engine's
        ``extra_local_paths``. A settings write that fails **rolls the share
        back**, because a mount point the engine does not know about is a share
        the owner can see nowhere and so has no way to remove again.
        """
        payload = {key: str(share.get(key, "") or "") for key in SHARE_FIELDS}
        mount_point = checked_mount_point(str(share.get("mount_point", "") or ""), payload["name"])
        installed = self._helper_call(
            ["add", *_arguments(payload, mount_point, self._uid, self._gid)], password
        )
        mount = str(installed.get("mount_point") or mount_point)
        label = str(installed.get("label") or "")
        try:
            # read after the install, so a change made in between is not lost:
            # the engine's own WebUI may be writing the same list
            current = self._settings.setting(EXTRA_LOCAL_PATHS)
            self._settings.set_settings({EXTRA_LOCAL_PATHS: entries.append(current, mount, label)})
        except (OSError, RuntimeError) as error:
            left = self._rollback(mount)
            message = f"the share is installed but the engine did not take it as a source: {error}"
            if left:
                message += f" -- and taking it back failed too: {left}"
            raise ShareError(message) from error
        logger.info("share %s added at %s", installed.get("name"), mount)
        return installed

    def remove_share(self, mount_point: str) -> dict[str, object]:
        """Unmount a share and forget it, from the list and from the system.

        A settings write that fails here is only a warning: the share is gone
        either way, and mounting it back to keep the list tidy would undo the
        removal the owner asked for. What is left is an entry the engine reports
        as an unavailable folder -- visible, and removable again. When the entry
        does leave the list, the source the engine indexed it under is forgotten
        in the photo index too (``_forget_source``): the Sources tab lists every
        indexed source, so without that the unmounted share would stay on screen
        with a stale count and no way to remove it again.
        """
        point = (mount_point or "").strip()
        if not point.startswith("/"):
            raise ShareError(f"{mount_point!r} is not a mount point")
        result = self._helper_call(["remove", point])
        try:
            current = self._settings.setting(EXTRA_LOCAL_PATHS)
            listed = entries.parse(current)
            self._settings.set_settings({EXTRA_LOCAL_PATHS: entries.without(current, point)})
        except (OSError, RuntimeError) as error:
            logger.warning("the share at %s is removed but still listed: %s", point, error)
            result = dict(result)
            result["warning"] = f"the engine still lists it: {error}"
        else:
            for entry in listed:
                if entries.path_of(entry) == point:
                    self._forget_source(_source_name(entry))
        logger.info("share at %s removed", point)
        return result

    # -- Google Drive ----------------------------------------------------------

    def add_drive_folder(self, folder: str) -> dict[str, object]:
        """Index one more Google Drive folder.

        The switch goes in the same change: the engine validates a *changed* entry
        even while its dependency is off, so a folder added to a frame with Drive
        off has to arrive together with the switch that turns it on.

        A pasted *link* is reduced to the folder id it carries before it is
        written, so the configuration holds ids and never URLs: a link's ``/u/N/``
        prefix and its query tail (``?resourcekey=...``) belong to the way the
        owner reached the folder, not to the folder itself. The same folder then
        pasted twice -- once as a link, once as an id -- is one entry, not two,
        which a plain string comparison would have missed. Whether Google knows
        the folder stays the engine's question (it validates on write); what is
        settled here is the shape, with the same patterns the engine's own
        ``folder_id`` uses, so an unreadable value is refused at once instead of
        coming back as a 400 from the engine.
        """
        target = drive_folder_id(_clean_folder(folder))
        if not target:
            raise ShareError("not a Google Drive folder id or link")
        folders = entries.parse(self._settings.setting(DRIVE_FOLDERS))
        if any(drive_folder_id(item) == target for item in folders):
            return {"ok": True, "folder": target, "folders": folders, "unchanged": True}
        folders = [*folders, target]
        self._settings.set_settings({DRIVE_FOLDERS: entries.SEPARATOR.join(folders), USE_DRIVE: 1})
        return {"ok": True, "folder": target, "folders": folders}

    def remove_drive_folder(self, folder: str) -> dict[str, object]:
        """Stop indexing ``folder``; the last one switches Drive off.

        Sending the emptied list alone would be **refused**: the engine checks
        every value after setting them all, and a changed entry with a non-empty
        new value is validated even while its dependency is off, so
        ``drive_folders=""`` while Drive is on comes back as a 400 ("drive_folders
        configuration entry is missing!") and the folder the owner just removed
        would stay. An entry *becoming* empty keeps its dependency, and an
        inactive entry is not validated, so with ``use_drive=0`` in the same change
        the empty list is accepted.
        """
        target = _clean_folder(folder)
        folders = entries.parse(self._settings.setting(DRIVE_FOLDERS))
        if target not in folders:
            return {"ok": True, "folder": target, "folders": folders, "unchanged": True}
        folders = [item for item in folders if item != target]
        values: dict[str, Any] = {DRIVE_FOLDERS: entries.SEPARATOR.join(folders)}
        if not folders:
            values[USE_DRIVE] = 0
        self._settings.set_settings(values)
        return {"ok": True, "folder": target, "folders": folders, "drive": bool(folders)}

    # -- the helper -------------------------------------------------------------

    def _helper_call(self, command: list[str], password: str = "") -> dict[str, object]:
        """One ``phrame-smb`` call: ``sudo -n`` it and read its JSON answer.

        The password goes on stdin and never in the argv -- an argument is
        readable in the process list by every user of the frame and ends up in the
        journal -- and the helper answers with one JSON object on stdout *even
        when it fails*, which is why a non-zero exit is read as an answer rather
        than as an exception.
        """
        argv = ["sudo", "-n", self._helper, *command]
        result = self._run(argv, f"{password}\n" if password else "")
        answer = _answer(result)
        if result.returncode != 0:
            detail = str(answer.get("error") or "").strip() or (result.stderr or "").strip()
            raise ShareError(detail or f"the helper exited with {result.returncode}")
        return answer

    def _forget_source(self, name: str) -> None:
        """Forget a removed source, ``name``: its index rows, its conversion
        records and its converted photos in the pre-convert cache.

        Removing the configuration entry stops the engine *reading* the folder,
        but the photos it already indexed stay in the index until someone asks
        it to forget them (it only prunes whole source lists, on its own
        schedule), and the Sources tab lists every source the index holds -- so
        without this the removed share would stay on screen forever, unmounted,
        with a stale count. The same three tables the engine's own
        ``keep_sources`` prunes are cleared here, together with the source's
        ``conversion_status`` records (an index predating the pre-convert
        watcher has no such table), in one short write: the index is WAL with a
        busy timeout (engine patch 0024), so the engine's own writes and this
        one take turns.

        The converted photos themselves live under the source's own folder in
        the pre-convert cache (:mod:`epiframe.update.precache`, engine patch
        0005), so that folder goes with them (see :meth:`_drop_cache`) -- the
        2027-01-02 case, where a removed share's cache went on eating the SD
        card long after the share was gone.

        Never raises: the removal itself succeeded, and a stale row is the lesser
        evil of failing the whole request -- the warning is logged and the next
        tab refresh shows whatever the index says.
        """
        self._drop_cache(name)
        if not name or not self._index.exists():
            return
        try:
            with closing(sqlite3.connect(self._index, timeout=BUSY_TIMEOUT_SECONDS)) as connection:
                for table in INDEX_TABLES:
                    connection.execute(f"DELETE FROM {table} WHERE source = ?", (name,))
                if connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table'"
                    " AND name = 'conversion_status'"
                ).fetchone():
                    connection.execute("DELETE FROM conversion_status WHERE source = ?", (name,))
                connection.commit()
        except sqlite3.Error as error:
            logger.warning("removed source %s, but the index still holds it: %s", name, error)

    def _drop_cache(self, name: str) -> None:
        """Remove the pre-convert cache folder of the removed source ``name``.

        The watcher stores every photo's converted display files under
        ``<cache>/<source>/<fingerprint>/<hash>`` (the engine's
        :func:`epiframe.update.precache.entry`), so the source's folder *is*
        the removed source's converted photos, and deleting it is what gives
        the SD card space back -- the cache is derived from the index, so
        nothing else is ever lost with it.

        A source name comes from a label or a folder name the owner configured;
        anything that is not a single path component (a ``/``, a ``.``) is
        refused here rather than resolved -- the removal must never walk out of
        the cache, whatever the configuration holds. Never raises either: a
        folder that will not go away (permissions, a second reader) leaves the
        quota sweep to reclaim it later, and says so in the journal.
        """
        if not name or "/" in name or name in (".", ".."):
            return
        folder = self._cache / name
        if not folder.is_dir():
            return
        try:
            shutil.rmtree(folder)
        except OSError as error:
            logger.warning(
                "removed source %s, but its cache folder is still there: %s", name, error
            )
        else:
            logger.info("removed the pre-convert cache of source %s", name)

    def _rollback(self, mount_point: str) -> str | None:
        """Take back a share the engine refused; ``None`` when it worked.

        A share whose list entry was never written is invisible in the Sources
        tab, so the owner would have no way to remove it from the phone -- the
        only honest answers are "nothing happened" or "nothing happened, and the
        frame could not undo it either", and the second one says so out loud.
        """
        try:
            self._helper_call(["remove", mount_point])
        except (ShareError, OSError) as error:
            logger.error("the share at %s could not be taken back: %s", mount_point, error)
            return str(error)
        logger.info("the share at %s was taken back after a refused settings change", mount_point)
        return None


def _default_cache_dir(index: Path) -> Path:
    """The pre-convert cache of the frame whose photo index is ``index``.

    The engine puts its cache at ``preconvert`` inside its data directory --
    the same directory that holds the photo index (:func:`epiframe.update.
    precache.cache_dir`, engine patch 0005) -- so on a frame it is simply the
    ``preconvert`` folder beside the index file this module already prunes
    (``PHRAME_PRECONVERT_DIR`` overrides it for tests).
    """
    return Path(os.environ.get(PRECONVERT_ENV) or index.parent / "preconvert")


def _source_name(entry: str) -> str:
    """The name the engine indexes one ``extra_local_paths`` entry under.

    The engine's own derivation (``epiframe.sources.local.local_folders``): the
    entry's label, else the folder's own name. A label the engine reserves, or
    one another entry already took, makes the engine index the folder under its
    whole path instead -- a hand-written edge case one entry cannot see, so a
    removal forgets the derived name; a collision-spelled row is left to the
    engine's own pruning.
    """
    path = entries.path_of(entry)
    label = entries.label_of(entry)
    return label or os.path.basename(os.path.normpath(path))


def _arguments(share: Mapping[str, str], mount_point: str, uid: int, gid: int) -> list[str]:
    """The helper's argv for one share -- and nothing that could be a secret.

    ``--uid``/``--gid`` are always given: the web UI runs as ``phrame``, so the
    mounted files must be owned by exactly the user that draws them.
    """
    return [
        "--name",
        str(share.get("name", "")),
        "--host",
        str(share.get("host", "")),
        "--share",
        str(share.get("share", "")),
        "--mount-point",
        mount_point,
        "--user",
        str(share.get("user", "")),
        "--domain",
        str(share.get("domain", "")),
        "--uid",
        str(uid),
        "--gid",
        str(gid),
    ]


def _answer(result: subprocess.CompletedProcess[str]) -> dict[str, object]:
    """The helper's answer: one JSON object on stdout, or a failure to read it."""
    text = (result.stdout or "").strip()
    try:
        answer = json.loads(text) if text else {}
    except ValueError:
        raise ShareError(f"the helper did not answer: {text[:200]!r}") from None
    if not isinstance(answer, dict):
        raise ShareError(f"the helper answered {text[:200]!r}")
    return {str(key): value for key, value in answer.items()}


def _clean_local_path(path: str) -> str:
    """An absolute folder path, checked for what would break the *list*.

    The engine reads any absolute directory and reports a missing one as
    unavailable, so existence is the frame's business, not this check's; what is
    checked here is what would corrupt the entry or the configuration file --
    the list delimiters and the ``=`` that would split the entry into a path and
    a label the owner never gave.
    """
    text = (path or "").strip()
    if not text:
        raise ShareError("no folder path was given")
    if not text.startswith("/"):
        raise ShareError(f"the folder path has to be absolute: {text!r}")
    for forbidden in LOCAL_FORBIDDEN:
        if forbidden in text:
            what = {
                ",": "a comma",
                "=": "an equals sign",
            }.get(forbidden, "a line break")
            raise ShareError(f"a folder path must not contain {what}")
    return os.path.normpath(text)


def _clean_label(name: str) -> str:
    """The label a local folder is indexed under, ``\"\"`` when it carries none.

    The engine derives a missing label from the folder's own name, so an empty
    name is the common case and fine. A label the engine reserves for one of its
    own sources is refused: two sources of one name share their scan state and
    remove each other's photos (see :mod:`smb.phrame_smb.entries`).
    """
    label = (name or "").strip()
    if not label:
        return ""
    if label in entries.RESERVED_LABELS:
        raise ShareError(f"the name {label!r} is reserved by the engine")
    for forbidden in LOCAL_FORBIDDEN:
        if forbidden in label:
            raise ShareError("the name must not contain a comma, an equals sign or a line break")
    return label


def _clean_folder(folder: str) -> str:
    """A Drive folder id or link, checked for what would break the *list*.

    Whether Google accepts the value is the engine's question, not this
    module's: it is the one with the Drive client and the key, and a wrong value
    comes back as a 400 with its own message and saves nothing. What is checked
    here is what would corrupt the list -- a comma is the delimiter and would
    silently become two entries, and a line break would end the entry in the
    configuration file.
    """
    text = (folder or "").strip()
    if not text:
        raise ShareError("no folder was given")
    for forbidden in FOLDER_FORBIDDEN:
        if forbidden in text:
            what = "a comma" if forbidden == "," else "a line break"
            raise ShareError(f"a folder must not contain {what}")
    return text


#: The shapes of a Google Drive folder link, mirroring the engine's
#: ``epiframe.sources.drive.LINK_PATTERN``: ``.../drive/folders/<id>``,
#: ``.../drive/u/0/folders/<id>`` or ``...?id=<id>``. The engine stays the
#: authority on what a folder id may *be* (it validates on add); these patterns
#: only pick the id out of a value the Sources tab is showing, so a mismatch
#: costs a missing metadata lookup, never a wrong folder.
_FOLDER_LINK = re.compile(r"/folders/([^/?#]+)|[?&]id=([^&#]+)")
_FOLDER_ID = re.compile(r"[A-Za-z0-9_-]{10,}")
#: The link of a folder when only its id is known (no metadata yet).
_DRIVE_FOLDER_URL = "https://drive.google.com/drive/folders/"


def drive_folder_id(value: str) -> str:
    """The folder id of a Drive folder id or link, or ``""`` when not readable.

    Best effort, for looking a configured folder up in the metadata the engine
    stored (which is keyed by id): a value that is already an id is returned as
    is, a link has its id picked out, and anything else reads as ``""``.
    """
    text = (value or "").strip()
    match = _FOLDER_LINK.search(text)
    candidate = (match.group(1) or match.group(2)) if match else text
    return candidate if _FOLDER_ID.fullmatch(candidate) else ""


def drive_folder_link(folder: str, info: Mapping[str, str] | None) -> str:
    """The cloud address of a Drive folder: its link, else one built from its id.

    The engine records the folder's ``webViewLink`` during a scan; a folder that
    has not been scanned yet (or whose metadata could not be read) still gets a
    working link built from its id, so the Sources tab can always lead to it.
    """
    link = str((info or {}).get("link") or "").strip()
    if link:
        return link
    folder_id = drive_folder_id(folder)
    return _DRIVE_FOLDER_URL + folder_id if folder_id else ""


def drive_folder_rows(
    folders: Sequence[str],
    meta: Mapping[str, Mapping[str, str]],
    stats: Mapping[str, Mapping[str, object]] | None = None,
) -> list[dict[str, object]]:
    """The configured Drive folders as the Sources tab shows them.

    Each row carries the folder's cloud *link*, its *name* and *owner* (from the
    metadata the engine stored during a scan, keyed by folder id), and the raw
    configured value under ``folder`` -- what the remove request sends back, so
    the engine matches the very entry the owner configured. A folder the scan
    has not described yet simply shows without its name and owner.

    ``stats`` (keyed by folder id, from :meth:`Sources._drive_root_stats`) adds
    the folder's own photo *count*, *date range* and conversion *progress*, so
    every folder card stands for itself like a local folder's -- the index
    records which configured folder each photo came from. A folder the index has
    not attributed yet carries no count (the tab then falls back to the Drive
    source's totals).
    """
    rows: list[dict[str, object]] = []
    for folder in folders:
        folder_id = drive_folder_id(folder)
        info = meta.get(folder_id, {})
        row: dict[str, object] = {
            "folder": folder,
            "link": drive_folder_link(folder, info),
            "name": str(info.get("name") or ""),
            "owner_name": str(info.get("owner_name") or ""),
            "owner_email": str(info.get("owner_email") or ""),
        }
        stat = (stats or {}).get(folder_id)
        if stat:
            row["count"] = stat.get("count")
            row["oldest"] = stat.get("oldest")
            row["newest"] = stat.get("newest")
            row["conversion"] = stat.get("conversion")
        rows.append(row)
    return rows
