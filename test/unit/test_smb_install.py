"""Installing and removing one NAS share (``smb/phrame_smb/install.py``).

This is the only part of the product that writes to the system: a ``0600``
credentials file, a generated ``.mount`` unit and the ``systemctl`` calls that
bring the share up. Everything here runs against a temporary directory and a
recording runner, so the tests never touch ``/etc`` or systemd -- what is pinned
is the *shape* of what would be written:

* the credentials file exists, holds the password and is ``0600``;
* the unit mounts read-only, bounds one attempt (``TimeoutSec=``) and never
  carries the password -- and **no** ``.automount`` is installed, because a
  hanging mount blocks the background indexer while an empty folder does not;
* a share that cannot be mounted right now is still installed (the next boot
  mounts it) and says so in its result;
* removal takes the unit, the credentials file and nothing else -- a unit file
  is never trusted with an arbitrary path;
* the engine's ``extra_local_paths`` entry is *reported*, not written: the
  engine owns its configuration file.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from smb.phrame_smb import entries
from smb.phrame_smb.config import ShareConfigError
from smb.phrame_smb.install import InstallError, InstallPaths, add, remove
from smb.phrame_smb.unit import MOUNT_TIMEOUT_SECONDS

MOUNT_POINT = "/mnt/phrame/family"


def share_data(**overrides: object) -> dict[str, object]:
    """A share as the helper's command line describes it."""
    data: dict[str, object] = {
        "name": "family",
        "host": "nas.local",
        "share": "photos",
        "mount_point": MOUNT_POINT,
        "user": "alice",
        "uid": 1000,
        "gid": 1000,
    }
    data.update(overrides)
    return data


class Runner:
    """The ``systemctl`` calls, recorded instead of run.

    ``fail`` names a command (a substring of its argv) that refuses, which is
    how a NAS that is off or a wrong password shows up.
    """

    def __init__(self, fail: str = "") -> None:
        self.calls: list[list[str]] = []
        self.fail = fail

    def __call__(self, argv: list[str]) -> None:
        self.calls.append(argv)
        if self.fail and self.fail in " ".join(argv):
            raise InstallError(f"{' '.join(argv)} exited 1: mount error")

    def ran(self, *words: str) -> bool:
        """Whether ``systemctl words …`` was run (the rest of the argv aside)."""
        return any(list(words) == argv[: len(words)] for argv in self.calls)


@pytest.fixture
def paths(tmp_path: Path) -> InstallPaths:
    """An installation in the test's own directory, never the frame's ``/etc``."""
    return InstallPaths(
        credentials_dir=tmp_path / "etc" / "phrame" / "smb",
        unit_dir=tmp_path / "etc" / "systemd" / "system",
    )


def unit_file(paths: InstallPaths, name: str = "mnt-phrame-family.mount") -> Path:
    return paths.unit_dir / name


def credentials_file(paths: InstallPaths) -> Path:
    return paths.credentials_dir / "family.cred"


def test_the_defaults_are_a_frames() -> None:
    """The helper runs as root on the frame; the places it writes are fixed."""
    assert InstallPaths().credentials_dir == Path("/etc/phrame/smb")
    assert InstallPaths().unit_dir == Path("/etc/systemd/system")


# ------------------------------------------------------------------ adding


def test_add_writes_the_credentials_file_for_the_engine_user(paths: InstallPaths) -> None:
    runner = Runner()
    result = add(share_data(), "s3cret", paths=paths, runner=runner)
    written = credentials_file(paths)
    assert written.read_text(encoding="utf-8") == "username=alice\npassword=s3cret\n"
    # 0600: the frame's one secret, readable by root alone
    assert stat.S_IMODE(written.stat().st_mode) == 0o600
    assert runner.ran("systemctl", "start", "mnt-phrame-family.mount")
    assert result["ok"] is True


def test_add_enables_the_mount_unit(paths: InstallPaths) -> None:
    """The unit is a boot mount: without the enable the share would silently
    disappear at the next reboot, however well it mounts today."""
    runner = Runner()
    add(share_data(), "s3cret", paths=paths, runner=runner)
    assert runner.ran("systemctl", "enable", "mnt-phrame-family.mount")
    # enabled before started: a share that mounts now must also mount at boot
    commands = [" ".join(argv) for argv in runner.calls]
    assert commands.index("systemctl enable mnt-phrame-family.mount") < commands.index(
        "systemctl start mnt-phrame-family.mount"
    )


def test_the_password_never_reaches_the_unit(paths: InstallPaths) -> None:
    add(share_data(), "s3cret", paths=paths, runner=Runner())
    text = unit_file(paths).read_text(encoding="utf-8")
    assert "s3cret" not in text
    assert f"credentials={credentials_file(paths)}" in text


def test_the_unit_mounts_read_only_with_a_bounded_attempt(paths: InstallPaths) -> None:
    """Read-only because the frame never writes to a share; bounded because a
    NAS that is off must not leave the frame waiting on the mount point."""
    add(share_data(), "s3cret", paths=paths, runner=Runner())
    text = unit_file(paths).read_text(encoding="utf-8")
    options = next(line for line in text.splitlines() if line.startswith("Options="))
    assert "ro" in options.split(",")
    assert f"TimeoutSec={MOUNT_TIMEOUT_SECONDS}" in text
    assert "What=//nas.local/photos" in text


def test_add_installs_no_automount(paths: InstallPaths) -> None:
    """An ``.automount`` makes the *first read* wait for the NAS, and the
    background indexer waits with it (ADR 0015)."""
    add(share_data(), "s3cret", paths=paths, runner=Runner())
    assert [path.name for path in paths.unit_dir.iterdir()] == ["mnt-phrame-family.mount"]


def test_an_automount_left_by_an_earlier_install_is_removed(paths: InstallPaths) -> None:
    runner = Runner()
    leftover = unit_file(paths, "mnt-phrame-family.automount")
    leftover.parent.mkdir(parents=True, exist_ok=True)
    leftover.write_text("[Automount]\nWhere=/mnt/phrame/family\n", encoding="utf-8")
    add(share_data(), "s3cret", paths=paths, runner=runner)
    assert not leftover.exists()
    assert runner.ran("systemctl", "stop", "mnt-phrame-family.automount")
    assert runner.ran("systemctl", "disable", "mnt-phrame-family.automount")


def test_a_share_that_cannot_be_mounted_is_still_installed(paths: InstallPaths) -> None:
    """The NAS is off or the password is wrong: the units stay, the result says
    it is not mounted, and the next boot mounts it. The frame goes on with an
    empty folder rather than refusing the share."""
    result = add(share_data(), "s3cret", paths=paths, runner=Runner(fail="start"))
    assert result["ok"] is True
    assert result["mounted"] is False
    assert "error" in result and "mount error" in str(result["error"])
    assert unit_file(paths).exists()
    assert credentials_file(paths).exists()


def test_a_guest_share_needs_no_credentials_file(paths: InstallPaths) -> None:
    add(share_data(user="", uid=None, gid=None), "", paths=paths, runner=Runner())
    assert not paths.credentials_dir.exists()
    text = unit_file(paths).read_text(encoding="utf-8")
    assert "credentials=" not in text
    assert "uid=" not in text


def test_adding_a_share_twice_refreshes_it(paths: InstallPaths) -> None:
    """A corrected password is all it takes: the file is rewritten, not refused
    as one that already exists."""
    add(share_data(), "wrong", paths=paths, runner=Runner())
    add(share_data(), "right", paths=paths, runner=Runner())
    assert "password=right" in credentials_file(paths).read_text(encoding="utf-8")


def test_the_result_carries_the_entry_for_the_engine(paths: InstallPaths) -> None:
    """The engine owns its configuration file, so the entry to append to
    ``extra_local_paths`` is reported and its caller writes it."""
    result = add(share_data(), "s3cret", paths=paths, runner=Runner())
    assert result["entry"] == f"{MOUNT_POINT}=family"
    assert result["label"] == "family"


@pytest.mark.parametrize(
    ("name", "mount_point", "label"),
    [
        # the share's own name, the usual case
        ("family", "/mnt/phrame/family", "family"),
        # a name the engine reserves for a source of its own: the folder's name
        # is taken next, so the share keeps a readable label all the same
        ("Drive", "/mnt/phrame/photos", "photos"),
        # and when even that is reserved the mount point is the label -- the one
        # thing two shares can never share
        ("Local", "/mnt/phrame/Local", "/mnt/phrame/Local"),
    ],
)
def test_the_label_written_for_the_engine(
    paths: InstallPaths, name: str, mount_point: str, label: str
) -> None:
    """Two sources of one name share their scan state and remove each other's
    photos, so a share labelled ``Drive`` would have its photos deleted by
    Drive's next sync (engine patch 0025, ADR 0015)."""
    data = share_data(name=name, mount_point=mount_point)
    result = add(data, "s3cret", paths=paths, runner=Runner())
    assert result["label"] == label
    assert result["entry"] == f"{mount_point}={label}"


def test_a_share_the_helper_cannot_use_is_refused_before_anything_is_written(
    paths: InstallPaths,
) -> None:
    runner = Runner()
    with pytest.raises(ShareConfigError):
        add(share_data(host="nas;rm -rf /"), "s3cret", paths=paths, runner=runner)
    assert runner.calls == []
    assert not paths.credentials_dir.exists()
    assert not paths.unit_dir.exists()


# ----------------------------------------------------------------- removal


def test_remove_takes_the_unit_and_the_credentials(paths: InstallPaths) -> None:
    runner = Runner()
    add(share_data(), "s3cret", paths=paths, runner=runner)
    result = remove(MOUNT_POINT, paths=paths, runner=runner)
    assert result["ok"] is True
    assert not unit_file(paths).exists()
    assert not credentials_file(paths).exists()
    assert runner.ran("systemctl", "stop", "mnt-phrame-family.mount")
    assert runner.ran("systemctl", "daemon-reload")
    removed = result["removed"]
    assert isinstance(removed, list)
    assert "mnt-phrame-family.mount" in removed


def test_remove_never_unlinks_a_path_a_unit_points_outside_its_directory(
    paths: InstallPaths, tmp_path: Path
) -> None:
    """A unit file is not a trusted source of paths: one written by hand (or by
    something else) must not be able to make the helper delete an arbitrary
    file with root's rights."""
    elsewhere = tmp_path / "secret.cred"
    elsewhere.write_text("password=hunter2\n", encoding="utf-8")
    paths.unit_dir.mkdir(parents=True, exist_ok=True)
    unit_file(paths).write_text(
        "[Mount]\nOptions=ro,credentials=" + str(elsewhere) + "\n", encoding="utf-8"
    )
    result = remove(MOUNT_POINT, paths=paths, runner=Runner())
    assert elsewhere.exists()
    removed = result["removed"]
    assert isinstance(removed, list)
    assert str(elsewhere) not in removed
    assert not unit_file(paths).exists()


def test_removing_a_share_that_is_not_installed_is_not_an_error(paths: InstallPaths) -> None:
    runner = Runner()
    result = remove(MOUNT_POINT, paths=paths, runner=runner)
    assert result == {"ok": True, "mount_point": MOUNT_POINT, "removed": []}
    assert runner.calls == []  # nothing was removed, so nothing to reload


def test_remove_refuses_a_mount_point_that_is_not_a_path(paths: InstallPaths) -> None:
    with pytest.raises(ShareConfigError):
        remove("family", paths=paths, runner=Runner())


# ------------------------------------------------- the engine's entry list


def test_appending_keeps_the_folders_already_there() -> None:
    """``extra_local_paths`` is one comma-separated value: an append that dropped
    the others would unindex the frame's other folders."""
    text = entries.append("/photos=Other", MOUNT_POINT, "family")
    assert text == f"/photos=Other,{MOUNT_POINT}=family"


def test_appending_a_share_twice_does_not_duplicate_it() -> None:
    text = entries.append(f"{MOUNT_POINT}=family", MOUNT_POINT, "family")
    assert entries.parse(text) == [f"{MOUNT_POINT}=family"]


def test_a_share_that_changed_its_label_moves_with_it() -> None:
    text = entries.append(f"{MOUNT_POINT}=old", MOUNT_POINT, "new")
    assert entries.parse(text) == [f"{MOUNT_POINT}=new"]


def test_removing_one_entry_leaves_the_others() -> None:
    text = entries.without(f"/photos=Other,{MOUNT_POINT}=family", MOUNT_POINT)
    assert text == "/photos=Other"


def test_removing_the_last_entry_leaves_an_empty_value() -> None:
    """An empty ``extra_local_paths`` *is* the engine's default -- no extra
    folders -- so the caller may write it back. (The Drive folder list is the
    opposite case: an empty value there is refused outright.)"""
    assert entries.without(f"{MOUNT_POINT}=family", MOUNT_POINT) == ""


def test_an_entry_added_without_a_label_is_found_by_its_path() -> None:
    text = entries.append(MOUNT_POINT, MOUNT_POINT, "family")
    assert entries.without(text, MOUNT_POINT) == ""


def test_blank_entries_are_dropped() -> None:
    assert entries.parse(" /a, ,/b ") == ["/a", "/b"]
    assert entries.parse(None) == []
