"""Adding and removing what feeds the frame, from the phone.

Two kinds of source can be added from the Sources tab, and neither is the
engine's business -- the engine only ever reads a folder list out of its own
configuration:

* **an SMB/NAS share** -- mounting one needs root, so the work goes to the
  ``phrame-smb`` root helper through the same narrow sudoers rule as
  ``phrame-wifi`` (the password on stdin, never on a command line), and the
  mount point is then appended to the engine's ``extra_local_paths`` so the
  share becomes a source of its own with its own events;
* **a Google Drive folder** -- nothing to install, only a folder id or a link in
  the engine's ``drive_folders``.

Both end in the same place: one entry of a configuration list. That is why this
module never writes a configuration file. The engine owns it, renders it from its
own template on every save and keeps a cached copy in the running process (engine
patch 0017), so a write behind its back would be either clobbered or invisible.
The settings REST seam the slide interval already uses is the way in: read the
current value, change one entry, write it back.

The share half is two steps, and the order matters. A mount point the engine does
not know about is a share the owner can see nowhere -- it is not in the Sources
tab, so there is no button to remove it with. A settings write that fails after a
successful install therefore **rolls the share back**: the helper unmounts and
uninstalls what it just installed, and the frame is left exactly as it was. After
a *removal* the same failure is only a warning -- the share is gone either way,
and mounting it again to keep a list tidy would be worse than a stale entry the
engine reports as an unavailable folder.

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
import subprocess
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from smb.phrame_smb import entries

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

#: The fields of one share as the Sources tab sends them. The password is not
#: among them -- it goes to the helper on stdin.
SHARE_FIELDS = ("name", "host", "share", "user", "domain")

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
    ) -> None:
        self._settings = settings
        self._helper = helper or helper_path()
        self._run = runner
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
            shares = self._share_rows(entries.parse(self._settings.setting(EXTRA_LOCAL_PATHS)))
            folders = entries.parse(self._settings.setting(DRIVE_FOLDERS))
            drive = _is_on(self._settings.setting(USE_DRIVE))
        except (OSError, RuntimeError) as error:
            logger.info("cannot read the configured sources: %s", error)
            return {
                "shares": [],
                "drive_folders": [],
                "drive": False,
                "drive_account": None,
                "error": str(error),
            }
        return {
            "shares": shares,
            "drive": drive,
            "drive_folders": folders,
            # the address folders have to be shared with (the add-folder form's
            # docs snippet); None when the frame has no readable key
            "drive_account": drive_account_email(self._settings),
        }

    @staticmethod
    def _share_rows(paths: list[str]) -> list[dict[str, object]]:
        """One row per configured folder, for the Sources tab.

        ``mounted`` is asked of the filesystem, not remembered: a NAS that is down
        is exactly what the owner wants to see here, and the engine reports an
        unreachable folder as unavailable rather than hanging on it.
        """
        rows = []
        for entry in paths:
            path = entries.path_of(entry)
            label = entries.label_of(entry)
            rows.append(
                {
                    # the label is the name the owner gave; an entry written by
                    # hand has none, and the folder's own name is the best guess
                    "name": label or os.path.basename(path) or path,
                    "mount_point": path,
                    "mounted": os.path.ismount(path),
                }
            )
        return rows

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
        as an unavailable folder -- visible, and removable again.
        """
        point = (mount_point or "").strip()
        if not point.startswith("/"):
            raise ShareError(f"{mount_point!r} is not a mount point")
        result = self._helper_call(["remove", point])
        try:
            current = self._settings.setting(EXTRA_LOCAL_PATHS)
            self._settings.set_settings({EXTRA_LOCAL_PATHS: entries.without(current, point)})
        except (OSError, RuntimeError) as error:
            logger.warning("the share at %s is removed but still listed: %s", point, error)
            result = dict(result)
            result["warning"] = f"the engine still lists it: {error}"
        logger.info("share at %s removed", point)
        return result

    # -- Google Drive ----------------------------------------------------------

    def add_drive_folder(self, folder: str) -> dict[str, object]:
        """Index one more Google Drive folder.

        The switch goes in the same change: the engine validates a *changed* entry
        even while its dependency is off, so a folder added to a frame with Drive
        off has to arrive together with the switch that turns it on.
        """
        target = _clean_folder(folder)
        folders = entries.parse(self._settings.setting(DRIVE_FOLDERS))
        if target in folders:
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
    folders: Sequence[str], meta: Mapping[str, Mapping[str, str]]
) -> list[dict[str, str]]:
    """The configured Drive folders as the Sources tab shows them.

    Each row carries the folder's cloud *link*, its *name* and *owner* (from the
    metadata the engine stored during a scan, keyed by folder id), and the raw
    configured value under ``folder`` -- what the remove request sends back, so
    the engine matches the very entry the owner configured. A folder the scan
    has not described yet simply shows without its name and owner.
    """
    rows: list[dict[str, str]] = []
    for folder in folders:
        info = meta.get(drive_folder_id(folder), {})
        rows.append(
            {
                "folder": folder,
                "link": drive_folder_link(folder, info),
                "name": str(info.get("name") or ""),
                "owner_name": str(info.get("owner_name") or ""),
                "owner_email": str(info.get("owner_email") or ""),
            }
        )
    return rows
