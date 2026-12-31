"""``phrame-smb``'s command line (``smb/phrame_smb/cli.py``).

The helper's contract with its caller is small and absolute: the password comes
in on **stdin**, one **JSON object** goes out on stdout, and the exit code says
whether the share was installed or removed. Pinned here is the mapping from the
command line to :func:`smb.phrame_smb.install.add` / ``remove`` and those two
rules -- including that a password ending in a space keeps that space, because a
password is not a word.

Nothing here reaches the frame's ``/etc``: the installation paths are pointed at
a temporary directory and the two install functions are replaced by recordings.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from smb.phrame_smb import cli
from smb.phrame_smb.config import ShareConfigError
from smb.phrame_smb.install import InstallError, InstallPaths

MOUNT_POINT = "/mnt/phrame/family"

#: A whole ``add`` command line, as the web UI builds it.
ADD = [
    "add",
    "--name",
    "family",
    "--host",
    "nas.local",
    "--share",
    "photos",
    "--mount-point",
    MOUNT_POINT,
    "--user",
    "alice",
    "--uid",
    "1000",
    "--gid",
    "1000",
]


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The helper's own directories, in the test's directory, and a stdin."""
    monkeypatch.setattr(
        cli,
        "InstallPaths",
        lambda: InstallPaths(credentials_dir=tmp_path / "cred", unit_dir=tmp_path / "units"),
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO("s3cret\n"))
    return tmp_path


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch, sandbox: Path) -> dict[str, Any]:
    """What the command line asked :mod:`smb.phrame_smb.install` to do."""
    calls: dict[str, Any] = {}

    def fake_add(share: object, password: str, *, paths: object) -> dict[str, object]:
        calls["add"] = (share, password, paths)
        return {"ok": True, "entry": f"{MOUNT_POINT}=family", "mounted": True}

    def fake_remove(mount_point: str, *, paths: object) -> dict[str, object]:
        calls["remove"] = (mount_point, paths)
        return {"ok": True, "mount_point": mount_point, "removed": ["mnt-phrame-family.mount"]}

    monkeypatch.setattr(cli, "add", fake_add)
    monkeypatch.setattr(cli, "remove", fake_remove)
    return calls


def test_the_command_line_becomes_the_share_description(recorded: dict[str, Any]) -> None:
    assert cli.main(ADD) == 0
    share, password, _paths = recorded["add"]
    assert share == {
        "name": "family",
        "host": "nas.local",
        "share": "photos",
        "mount_point": MOUNT_POINT,
        "user": "alice",
        "domain": "",
        "smb_version": None,
        "extra_options": "",
        "uid": 1000,
        "gid": 1000,
    }
    assert password == "s3cret"


def test_what_was_not_given_is_left_to_the_share_defaults(
    recorded: dict[str, Any],
) -> None:
    """An absent ``--uid`` must not pin the owner to ``None`` here: the share
    decides that (``ShareConfig`` falls back to 0 for a share with a user)."""
    cli.main(
        ["add", "--name", "family", "--host", "nas", "--share", "p", "--mount-point", MOUNT_POINT]
    )
    share, _password, _paths = recorded["add"]
    assert "uid" not in share and "gid" not in share


def test_the_password_comes_from_stdin_and_never_from_an_argument(
    recorded: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """An argument would be readable in the process list by every user of the
    frame, so the helper does not take one at all."""
    cli.main(ADD + ["--password", "s3cret"])
    assert capsys.readouterr().out.startswith('{"error"')
    assert "add" not in recorded  # nothing was installed


@pytest.mark.parametrize(
    ("typed", "read"),
    [
        ("s3cret\n", "s3cret"),  # the line ending is the transport, not the value
        ("s3cret\r\n", "s3cret"),  # and a Windows one goes too
        ("s3cret ", "s3cret "),  # a trailing space is part of a password
        ("s3cret\nmore\n", "s3cret"),  # only the first line is the password
        ("\n", ""),  # a guest share: an empty line, nothing else
    ],
)
def test_the_password_is_read_as_typed(
    typed: str,
    read: str,
    monkeypatch: pytest.MonkeyPatch,
    recorded: dict[str, Any],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(typed))
    cli.main(ADD)
    assert recorded["add"][1] == read


def test_remove_takes_the_mount_point(recorded: dict[str, Any]) -> None:
    assert cli.main(["remove", MOUNT_POINT]) == 0
    assert recorded["remove"][0] == MOUNT_POINT


def test_the_result_is_one_json_object_on_stdout(
    recorded: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """The caller parses stdout; a log line beside it would break that."""
    cli.main(ADD)
    out = capsys.readouterr().out
    assert json.loads(out) == {"entry": f"{MOUNT_POINT}=family", "mounted": True, "ok": True}
    # sorted keys, so two runs of the same command are byte-identical
    assert out == json.dumps(json.loads(out), sort_keys=True) + "\n"


def test_a_czech_share_name_stays_readable(
    sandbox: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``ensure_ascii=False``: the owner reads this over ssh, and escaped code
    points are not a name."""
    monkeypatch.setattr(
        cli, "add", lambda share, password, *, paths: {"ok": True, "name": "Bartošovi"}
    )
    cli.main(ADD)
    assert "Bartošovi" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ShareConfigError("host 'nas;rm' is not safe"), "not safe"),
        (InstallError("systemctl daemon-reload exited 1: denied"), "denied"),
        (PermissionError(13, "Permission denied"), "Permission denied"),
    ],
)
def test_a_failure_is_reported_and_exits_one(
    sandbox: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Every failure is the same JSON object with ``ok: false`` -- a traceback on
    stderr would leave the caller with nothing to parse."""

    def broken(share: object, password: str, *, paths: object) -> dict[str, object]:
        raise error

    monkeypatch.setattr(cli, "add", broken)
    assert cli.main(ADD) == 1
    reported = json.loads(capsys.readouterr().out)
    assert reported["ok"] is False
    assert expected in reported["error"]


@pytest.mark.parametrize("argv", [[], ["remove"], ["nope"], ["add", "--uid", "x"]])
def test_a_command_line_that_makes_no_sense_is_still_json(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 2 says "the command line was wrong"; the body still parses."""
    assert cli.main(argv) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_a_share_the_helper_cannot_use_is_refused(
    sandbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The real validation, through the real entry point: nothing is written and
    the reason comes back as JSON."""
    hostile = ADD.copy()
    hostile[4] = "nas;rm -rf /"  # the --host value
    assert cli.main(hostile) == 1
    reported = json.loads(capsys.readouterr().out)
    assert reported["ok"] is False
    assert not (sandbox / "cred").exists()
    assert not (sandbox / "units").exists()
