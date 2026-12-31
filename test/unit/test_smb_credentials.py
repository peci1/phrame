"""CIFS credentials files (``phrame_smb/credentials.py``): format and 0600 safety."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from smb.phrame_smb.credentials import credentials_content, write_credentials


class TestContent:
    def test_user_and_password(self) -> None:
        assert credentials_content("alice", "s3cret") == "username=alice\npassword=s3cret\n"

    def test_domain_appended(self) -> None:
        assert credentials_content("alice", "s3cret", "CORP") == (
            "username=alice\npassword=s3cret\ndomain=CORP\n"
        )

    def test_empty_password(self) -> None:
        assert credentials_content("alice", "") == "username=alice\npassword=\n"


class TestWrite:
    def test_writes_content_with_0600(self, tmp_path: Path) -> None:
        path = tmp_path / "family.cred"
        write_credentials(path, "alice", "s3cret")
        assert path.read_text() == "username=alice\npassword=s3cret\n"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    def test_creates_missing_parent(self, tmp_path: Path) -> None:
        path = tmp_path / "smb" / "family.cred"
        write_credentials(path, "alice", "s3cret")
        assert path.is_file()

    def test_refuses_to_overwrite(self, tmp_path: Path) -> None:
        path = tmp_path / "family.cred"
        write_credentials(path, "alice", "first")
        with pytest.raises(FileExistsError):
            write_credentials(path, "alice", "second")
        assert path.read_text() == "username=alice\npassword=first\n"

    def test_overwrite_when_asked(self, tmp_path: Path) -> None:
        path = tmp_path / "family.cred"
        write_credentials(path, "alice", "first")
        write_credentials(path, "alice", "second", overwrite=True)
        assert path.read_text() == "username=alice\npassword=second\n"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    def test_no_temp_files_left_behind(self, tmp_path: Path) -> None:
        path = tmp_path / "family.cred"
        write_credentials(path, "alice", "s3cret")
        leftovers = [p.name for p in tmp_path.iterdir() if p.name != "family.cred"]
        assert leftovers == []

    def test_password_not_world_readable(self, tmp_path: Path) -> None:
        # the whole point: the secret file is owner-only even under a lax umask
        old_mask = os.umask(0o000)
        try:
            path = tmp_path / "family.cred"
            write_credentials(path, "alice", "s3cret")
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        finally:
            os.umask(old_mask)
