"""systemd unit generation (``smb/phrame_smb/unit.py``).

A CIFS share is mounted by a native systemd ``.mount`` unit (not an fstab
line, not a root daemon): ``mount.cifs`` is then systemd's job, including
ordering after the network and giving up on a NAS that is off. ePiframe's
local source treats the not-yet-mounted point as "unavailable" and picks the
photos up once the share appears.

Two shapes are supported, and the frame uses the first:

* **a boot mount with a bounded attempt** -- :func:`mount_unit` alone, mounted
  at boot and given up on after :data:`MOUNT_TIMEOUT_SECONDS`. A share that
  cannot be mounted leaves the mount point an empty folder, which the engine
  reports as an unavailable source; the frame keeps working and the share comes
  back by itself on the next boot. This is "nofail" in systemd's terms: the
  ``nofail`` fstab option has no meaning in a native unit, and what makes a
  failure harmless there is that nothing requires the unit (no
  ``RequiresMountsFor=``, no other unit ``Wants=`` it) and that the mount
  attempt is bounded. **No ``.automount``** -- see below;
* **an on-demand mount** -- :func:`automount_unit` beside it, for a share that
  is read rarely and should not be mounted at all until something touches it.
  The phone's "add a share" does *not* install it: a hanging mount blocks the
  background indexer for as long as the CIFS client keeps waiting, and the
  engine can cope with an empty folder but not with a directory that never
  answers (ADR 0015).

Everything here is pure string generation, so it is fully testable on the
development host; installing the units is the deployment's job (see the ADR and
:mod:`smb.phrame_smb.install`).
"""

from __future__ import annotations

from .config import ShareConfig

#: How long systemd waits for one ``mount.cifs`` attempt before giving up.
#: Without it a unit whose NAS is off stays "activating" for the kernel's own
#: CIFS timeout, which on a Pi is minutes -- long enough for the frame's first
#: photo change to still be waiting on the mount point.
MOUNT_TIMEOUT_SECONDS = 60


def unit_name_stem(mount_point: str) -> str:
    """The systemd unit-name stem for a mount point path (no ``.mount`` suffix).

    ``/mnt/phrame/nas`` -> ``mnt-phrame-nas``: the leading ``/`` is dropped and
    the rest become ``-``; any character that is not valid in a unit name is
    escaped as ``\\xNN``. (``ShareConfig`` already restricts mount points to
    safe characters, so the escape path is a safety net, not the common case.)
    """
    stem = mount_point.replace("/", "-")
    if stem.startswith("-"):
        stem = stem[1:]
    escaped: list[str] = []
    for char in stem:
        if char.isalnum() or char in "._:-":
            escaped.append(char)
        else:
            escaped.extend(f"\\x{byte:02x}" for byte in char.encode("utf-8"))
    return "".join(escaped)


def _options(share: ShareConfig, credentials_path: str | None) -> str:
    options = share.cifs_options()
    if credentials_path and not share.is_guest:
        options.insert(0, f"credentials={credentials_path}")
    return ",".join(options)


def mount_unit(
    share: ShareConfig,
    credentials_path: str | None = None,
    *,
    timeout: int = MOUNT_TIMEOUT_SECONDS,
) -> str:
    """The ``.mount`` unit text for ``share``.

    ``credentials_path`` is the installed location of the ``0600`` credentials
    file; it is referenced (never inlined) so the password stays out of the
    unit, ``ps`` and the shell history. Guest shares need no credentials file.

    ``timeout`` bounds one mount attempt (``TimeoutSec=``); see the module
    docstring for why a bounded boot mount is what the frame wants.
    """
    return f"""\
[Unit]
Description=phrame NAS share {share.name} ({share.source})
After=network-online.target remote-fs.target
Wants=network-online.target
# "nofail" for a native mount unit: nothing requires this unit, so a share that
# cannot be mounted does not stop the boot and the frame goes on with the mount
# point empty. Do NOT add an fstab-style `nofail` to Options= below -- mount.cifs
# refuses the option it does not know and the mount would never work.

[Mount]
What={share.source}
Where={share.mount_point}
Type=cifs
Options={_options(share, credentials_path)}
TimeoutSec={timeout}

[Install]
WantedBy=multi-user.target
"""


def automount_unit(share: ShareConfig) -> str:
    """The companion ``.automount`` unit: mount on first access, stay mounted.

    The on-demand alternative to the bounded boot mount (see the module
    docstring). Installing it is a deliberate choice, not the default: it makes
    the *first read* of the point wait for the NAS, and a background indexer
    reading a hanging mount point waits with it.
    """
    return f"""\
[Unit]
Description=phrame NAS share automount {share.name} ({share.source})

[Automount]
Where={share.mount_point}

[Install]
WantedBy=multi-user.target
"""
