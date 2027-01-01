"""``phrame-smb``: add or remove one NAS share (the helper's command line).

The privileged half of "add a share from the phone", reached the way
``phrame-wifi`` is: the web UI runs ``sudo -n /usr/local/bin/phrame-smb …`` and
``deploy/device/phrame-smb`` lands here as root. Two rules shape the whole
interface:

* **the password comes in on stdin, never as an argument** -- an argument is
  readable in the process list by every user of the frame and ends up in the
  journal;
* **every outcome is one JSON object on stdout** -- a success, a value the
  share refuses, a ``systemctl`` that would not run. The caller parses stdout
  instead of reading a log, so it must never have to.

::

    $ printf 's3cret\\n' | sudo -n phrame-smb add --name family --host nas.local \\
          --share photos --mount-point /mnt/phrame/family --user alice \\
          --uid 1000 --gid 1000
    {"entry": "/mnt/phrame/family=family", "label": "family",
     "mount_point": "/mnt/phrame/family", "mounted": true, "name": "family",
     "ok": true, "unit": "mnt-phrame-family.mount"}

    $ sudo -n phrame-smb remove /mnt/phrame/family
    {"mount_point": "/mnt/phrame/family", "ok": true, "removed": ["…"]}

``entry`` is what the caller appends to the engine's ``extra_local_paths``: the
helper does not write the engine's configuration itself, because the engine owns
that file and is the only process that may save it (see
:mod:`smb.phrame_smb.install`).

The exit code is ``0`` only when the share was installed or removed; ``1`` means
it failed and ``2`` that the command line itself was wrong.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import NoReturn

from .config import ShareConfigError
from .install import InstallError, InstallPaths, add, remove

#: The usage the parser reports. The password is the first line of stdin, so it
#: is not an argument and does not appear here.
USAGE = (
    "phrame-smb add --name NAME --host HOST --share SHARE --mount-point PATH"
    " [--user USER] [--domain DOMAIN] [--uid UID] [--gid GID]"
    " [--smb-version VERSION] [--extra-options OPTIONS]"
    " | phrame-smb remove MOUNT_POINT"
)


class _Parser(argparse.ArgumentParser):
    """An argparse that answers in the helper's own language.

    A usage error is reported like every other failure -- one JSON object on
    stdout -- because the caller runs this over sudo and parses stdout; a
    paragraph of English on stderr would be invisible to it.
    """

    def error(self, message: str) -> NoReturn:
        _print({"ok": False, "error": message})
        raise SystemExit(2)


def build_parser() -> argparse.ArgumentParser:
    """``add`` one share, or ``remove`` one by its mount point.

    ``add``'s options are not required by argparse on purpose: a missing value
    is a fact about the share, and :meth:`ShareConfig.from_dict` reports it the
    way every other failure is reported, so the caller reads one dialect.
    """
    parser = _Parser(prog="phrame-smb", usage=USAGE, add_help=False)
    commands = parser.add_subparsers(dest="command", required=True)
    # each subcommand states its own usage: argparse would otherwise prepend the
    # parser's to the subcommand's help, which reads as one run-on line
    share = commands.add_parser(
        "add", help="install a share and mount it", usage="phrame-smb add [options]"
    )
    share.add_argument("--name", default="", help="the share's name, also its source label")
    share.add_argument("--host", default="", help="the NAS host name or address")
    share.add_argument(
        "--share", default="", help="the share name, optionally with folders below it"
    )
    share.add_argument(
        "--mount-point", default="", help="where to mount it, e.g. /mnt/phrame/family"
    )
    share.add_argument("--user", default="", help="the SMB user; empty is a guest share")
    share.add_argument("--domain", default="", help="the SMB domain, when the NAS needs one")
    share.add_argument("--uid", type=int, help="uid owning the mounted files")
    share.add_argument("--gid", type=int, help="gid owning the mounted files")
    share.add_argument("--smb-version", default=None, help="SMB protocol version, e.g. 3.0")
    share.add_argument(
        "--extra-options", default="", help="further mount.cifs options, space separated"
    )
    gone = commands.add_parser(
        "remove",
        help="unmount a share and remove what it installed",
        usage="phrame-smb remove MOUNT_POINT",
    )
    gone.add_argument("mount_point", help="the mount point the share was installed at")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one operation, print its result and hand back the exit code.

    ``argv`` defaults to ``sys.argv[1:]``; the tests pass their own.
    """
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exit_:
        return int(exit_.code or 0)
    try:
        if args.command == "add":
            result = add(_payload(args), _read_password(), paths=InstallPaths())
        else:
            result = remove(args.mount_point, paths=InstallPaths())
    except (ShareConfigError, InstallError, OSError) as error:
        _print({"ok": False, "error": f"{type(error).__name__}: {error}"})
        return 1
    _print(result)
    return 0 if result.get("ok") else 1


def _payload(args: argparse.Namespace) -> dict[str, object]:
    """The share description :func:`install.add` takes -- everything except the
    password, which travels on its own so that it never becomes an argument."""
    values: dict[str, object] = {
        "name": args.name,
        "host": args.host,
        "share": args.share,
        "mount_point": args.mount_point,
        "user": args.user,
        "domain": args.domain,
        "smb_version": args.smb_version,
        "extra_options": args.extra_options,
    }
    # only what was given: an absent --uid/--gid leaves ShareConfig's own
    # default in place instead of pinning it to None here
    for option, value in (("uid", args.uid), ("gid", args.gid)):
        if value is not None:
            values[option] = value
    return values


def _read_password() -> str:
    """The share's password: the first line of stdin, its line ending dropped.

    Only the line ending goes, not whitespace -- a password may end with a
    space and that space is part of it. :class:`ShareConfig` already refuses a
    line break inside one, so what is left is exactly what was typed.
    """
    return sys.stdin.readline().rstrip("\r\n")


def _print(result: dict[str, object]) -> None:
    """One JSON object on stdout: the helper's whole contract with its caller."""
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    sys.exit(main())
