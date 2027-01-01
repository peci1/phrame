"""Installing and removing one share (``smb/phrame_smb/install.py``).

The privileged half of "add a NAS share from the phone", and the only place
that writes to the system: the ``0600`` credentials file, the generated
``.mount`` unit and the ``systemctl`` calls that bring the share up.
:mod:`smb.phrame_smb.__main__` (reached through ``/usr/local/bin/phrame-smb``,
the same narrow-sudoers-helper pattern as ``phrame-wifi``) is the command line
around it; the web UI reaches that over sudo.

Three things it deliberately does **not** do:

* it does not write the engine's configuration. The share becomes an indexed
  source through ``extra_local_paths``, and the engine is the only process that
  may save its own config file -- so this reports the entry to append
  (``entry`` in the result) and the web UI asks the engine to add it;
* it does not install an ``.automount`` (see :mod:`smb.phrame_smb.unit`: a
  hanging mount blocks the background indexer, an empty folder does not), and it
  removes one left over by an earlier installation;
* it never puts the password on a command line -- it comes in on stdin and
  lands in the credentials file only.

A share that cannot be mounted right now (the NAS is off, the password is
wrong) still installs: the result says ``"mounted": false`` with the reason, the
frame goes on with an empty folder, and the next boot mounts it.
"""

from __future__ import annotations

import logging
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import entries
from .config import ShareConfig, ShareConfigError
from .credentials import write_credentials
from .unit import mount_unit, unit_name_stem

logger = logging.getLogger(__name__)

#: Where the credentials files live: outside the repository, ``0600``, owned by
#: root -- the same place the ADR puts the frame's other secrets.
CREDENTIALS_DIR = Path("/etc/phrame/smb")

#: Where systemd keeps units an administrator (here: this helper) installed.
UNIT_DIR = Path("/etc/systemd/system")

#: Runs one command as root. Raises :class:`InstallError` when it fails.
Runner = Callable[[list[str]], None]


class InstallError(RuntimeError):
    """A command the installation needs refused (systemd, mount.cifs, ...)."""


@dataclass(frozen=True)
class InstallPaths:
    """The places an installation touches; the defaults are a frame's."""

    credentials_dir: Path = CREDENTIALS_DIR
    unit_dir: Path = UNIT_DIR


def run_command(argv: list[str]) -> None:
    """Run ``argv`` as root; raise :class:`InstallError` with its output."""
    result = subprocess.run(argv, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise InstallError(f"{' '.join(argv)} exited {result.returncode}: {detail}")


def add(
    share: ShareConfig | dict[str, object],
    password: str = "",
    *,
    paths: InstallPaths = InstallPaths(),
    runner: Runner = run_command,
) -> dict[str, object]:
    """Install ``share`` and mount it; the JSON-ready result of the operation.

    ``password`` is the share's password (empty for a guest share); it is never
    part of a command line. Adding a share that is already installed refreshes
    it: the credentials and the unit are rewritten and the mount started again,
    so a corrected password is all it takes.
    """
    config = share if isinstance(share, ShareConfig) else ShareConfig.from_dict(share)
    label = entries.label_for(config.name, config.mount_point)
    credentials = paths.credentials_dir / config.credentials_filename
    result: dict[str, object] = {
        "ok": True,
        "name": config.name,
        "label": label,
        "mount_point": config.mount_point,
        # what the caller appends to the engine's extra_local_paths
        "entry": entries.entry_for(config.mount_point, label),
        "unit": config.mount_unit_name,
        "mounted": False,
    }
    if config.is_guest:
        # a guest share needs no credentials file at all
        credentials = Path("")
    else:
        # overwrite: re-adding a share with a corrected password must work, and
        # the file is ours (0600, in our directory) either way
        write_credentials(credentials, config.user, password, config.domain, overwrite=True)

    _drop_automount(config, paths=paths, runner=runner)
    _write_unit(config, credentials, paths=paths)
    runner(["systemctl", "daemon-reload"])
    try:
        # enable before start: the unit is a boot mount, and without the enable
        # the share would silently disappear at the next reboot
        runner(["systemctl", "enable", config.mount_unit_name])
        runner(["systemctl", "start", config.mount_unit_name])
    except InstallError as error:
        # not fatal: the units are installed and enabled, the next boot mounts
        # the share and the engine reports the folder as unavailable until then
        result["error"] = str(error)
        logger.info("share %s installed but not mounted: %s", config.name, error)
        return result
    result["mounted"] = os.path.ismount(config.mount_point)
    return result


def remove(
    mount_point: str,
    *,
    paths: InstallPaths = InstallPaths(),
    runner: Runner = run_command,
) -> dict[str, object]:
    """Unmount ``mount_point`` and remove everything the installation left.

    Identified by the mount point rather than the share's name: that is the unit
    name's basis, and the entry the caller removes from the engine's list is
    keyed by the same path. The credentials file is found through the unit's own
    ``credentials=`` option -- read before the unit goes -- and is only deleted
    when it lies in the credentials directory: a unit file is never trusted for
    an arbitrary path.
    """
    if not mount_point.startswith("/"):
        raise ShareConfigError(f"mount_point {mount_point!r} is not an absolute path")
    stem = unit_name_stem(mount_point)
    unit = paths.unit_dir / f"{stem}.mount"
    automount = paths.unit_dir / f"{stem}.automount"
    credentials = _credentials_of(unit, paths)
    removed: list[str] = []
    for path, name in ((automount, f"{stem}.automount"), (unit, f"{stem}.mount")):
        if not path.exists():
            continue
        _stop(name, runner=runner)
        path.unlink()
        removed.append(name)
    if credentials is not None:
        credentials.unlink()
        removed.append(str(credentials))
    if removed:
        runner(["systemctl", "daemon-reload"])
    logger.info("share at %s removed (%s)", mount_point, ", ".join(removed) or "nothing")
    return {"ok": True, "mount_point": mount_point, "removed": removed}


# -- the pieces ---------------------------------------------------------------


def _write_unit(config: ShareConfig, credentials: Path, *, paths: InstallPaths) -> None:
    paths.unit_dir.mkdir(parents=True, exist_ok=True)
    text = mount_unit(config, str(credentials) if credentials and not config.is_guest else None)
    (paths.unit_dir / config.mount_unit_name).write_text(text, encoding="utf-8")


def _drop_automount(config: ShareConfig, *, paths: InstallPaths, runner: Runner) -> None:
    """Take an ``.automount`` out of the way, if an earlier install left one.

    The frame mounts at boot with a bounded attempt instead: a hanging mount
    blocks whoever reads the point (ADR 0015, and the reason this helper exists
    in the shape it does).
    """
    automount = paths.unit_dir / config.automount_unit_name
    if not automount.exists():
        return
    _stop(config.automount_unit_name, runner=runner)
    automount.unlink()


def _stop(unit: str, *, runner: Runner) -> None:
    """Stop and disable ``unit``; a unit that is not running is not an error."""
    for argv in (["systemctl", "stop", unit], ["systemctl", "disable", unit]):
        try:
            runner(argv)
        except InstallError as error:
            logger.info("could not %s: %s", " ".join(argv), error)


def _credentials_of(unit: Path, paths: InstallPaths) -> Path | None:
    """The credentials file a unit refers to, when it is one of ours."""
    if not unit.exists():
        return None
    for line in unit.read_text(encoding="utf-8").splitlines():
        if not line.startswith("Options=") or "credentials=" not in line:
            continue
        for option in line[len("Options=") :].split(","):
            if option.startswith("credentials="):
                candidate = Path(option[len("credentials=") :])
                if candidate.parent == paths.credentials_dir and candidate.is_file():
                    return candidate
    return None
