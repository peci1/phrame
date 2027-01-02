"""systemd unit generation (``phrame_smb/unit.py``)."""

from __future__ import annotations

from smb.phrame_smb.config import ShareConfig
from smb.phrame_smb.unit import automount_unit, mount_unit, unit_name_stem


def share(**overrides: object) -> ShareConfig:
    data: dict[str, object] = {
        "name": "family",
        "host": "nas.local",
        "share": "photos",
        "mount_point": "/mnt/phrame/family",
        "user": "alice",
        "password": "s3cret",
        "uid": 1000,
        "gid": 1000,
    }
    data.update(overrides)
    return ShareConfig(**data)  # type: ignore[arg-type]


class TestUnitNameStem:
    def test_simple_path(self) -> None:
        assert unit_name_stem("/mnt/phrame/family") == "mnt-phrame-family"

    def test_root_level(self) -> None:
        assert unit_name_stem("/photos") == "photos"

    def test_escapes_unsafe_characters(self) -> None:
        # ShareConfig would reject these; the helper is correct on its own
        assert unit_name_stem("/mnt/my share") == "mnt-my\\x20share"

    def test_escapes_non_ascii_like_systemd_escape(self) -> None:
        # the owner's share: a diacritic folder must come out exactly as
        # ``systemd-escape -p --suffix=mount`` spells it, or systemd would not
        # recognise the unit name as covering the path (verified on the frame:
        # Š -> \xc5\xa0, Á -> \xc3\x81)
        assert unit_name_stem("/mnt/phrame/Šumava") == "mnt-phrame-\\xc5\\xa0umava"
        assert unit_name_stem("/mnt/phrame/Á") == "mnt-phrame-\\xc3\\x81"

    def test_escapes_a_literal_dash_like_systemd_escape(self) -> None:
        # an unescaped ``-`` in a mount unit name stands for a ``/`` separator,
        # so a real dash is escaped to keep the name reversible (systemd-escape
        # turns /mnt/a-b into mnt-a\x2db)
        assert unit_name_stem("/mnt/phrame/a-b") == "mnt-phrame-a\\x2db"


class TestMountUnit:
    def test_structure(self) -> None:
        text = mount_unit(share(), "/etc/phrame/smb/family.cred")
        assert "[Mount]" in text
        assert "What=//nas.local/photos" in text
        assert "Where=/mnt/phrame/family" in text
        assert "Type=cifs" in text
        assert "After=network-online.target" in text

    def test_references_credentials_file_not_inlines_it(self) -> None:
        text = mount_unit(share(), "/etc/phrame/smb/family.cred")
        assert "credentials=/etc/phrame/smb/family.cred" in text
        assert "s3cret" not in text  # the password never reaches the unit

    def test_options_include_uid_gid_iocharset(self) -> None:
        text = mount_unit(share(), "/etc/phrame/smb/family.cred")
        options = [line for line in text.splitlines() if line.startswith("Options=")][0]
        assert "uid=1000" in options
        assert "gid=1000" in options
        assert "iocharset=utf8" in options

    def test_mount_is_read_only(self) -> None:
        # the frame reads photos from the share and never writes to it
        text = mount_unit(share(), "/etc/phrame/smb/family.cred")
        options = [line for line in text.splitlines() if line.startswith("Options=")][0]
        assert "ro" in options.split(",")

    def test_guest_share_has_no_credentials(self) -> None:
        text = mount_unit(share(user="", password=""), None)
        assert "credentials=" not in text
        assert "uid=" not in text

    def test_smb_version_in_options(self) -> None:
        text = mount_unit(share(smb_version="3.0"), None)
        assert "vers=3.0" in text


class TestAutomountUnit:
    def test_structure(self) -> None:
        text = automount_unit(share())
        assert "[Automount]" in text
        assert "Where=/mnt/phrame/family" in text
        assert "WantedBy=multi-user.target" in text

    def test_no_secret_in_the_automount(self) -> None:
        assert "s3cret" not in automount_unit(share())
