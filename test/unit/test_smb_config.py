"""SMB share configuration validation and derivations (``phrame_smb/config.py``)."""

from __future__ import annotations

import pytest

from smb.phrame_smb.config import ShareConfig, ShareConfigError


def share(**overrides: object) -> ShareConfig:
    data: dict[str, object] = {
        "name": "family",
        "host": "nas.local",
        "share": "photos",
        "mount_point": "/mnt/phrame/family",
    }
    data.update(overrides)
    return ShareConfig(**data)  # type: ignore[arg-type]


class TestValidConfig:
    def test_minimal(self) -> None:
        config = share()
        assert config.source == "//nas.local/photos"
        assert config.is_guest
        assert config.mount_unit_name == "mnt-phrame-family.mount"
        assert config.automount_unit_name == "mnt-phrame-family.automount"
        assert config.credentials_filename == "family.cred"

    def test_authenticated(self) -> None:
        config = share(user="alice", password="s3cret", uid=1000, gid=1000)
        assert not config.is_guest
        assert config.cifs_options() == ["ro", "iocharset=utf8", "uid=1000", "gid=1000"]

    def test_guest_options_ask_for_a_guest_session(self) -> None:
        # an anonymous share gets ``guest`` so the mount does not depend on the
        # server mapping a wrong-user login to guest, and no uid/gid (a guest
        # session has no authenticated user to own the files)
        assert share().cifs_options() == ["ro", "iocharset=utf8", "guest"]
        options = share().cifs_options()
        assert not any(option.startswith("uid=") for option in options)
        assert not any(option.startswith("gid=") for option in options)

    def test_authenticated_options_have_no_guest(self) -> None:
        # the ``guest`` option is only for anonymous shares
        config = share(user="alice", password="s3cret", uid=1000, gid=1000)
        assert "guest" not in config.cifs_options()

    def test_name_and_mount_point_carry_letters_of_any_script(self) -> None:
        # the owner's share: a diacritic name and the mount point derived from it
        config = share(name="Šumava", mount_point="/mnt/phrame/Šumava")
        assert config.name == "Šumava"
        assert config.mount_unit_name == "mnt-phrame-\\xc5\\xa0umava.mount"

    def test_name_still_rejects_delimiters_and_separators(self) -> None:
        # the relaxation is for letters of any script, not for the characters
        # that would break the credentials file, the unit or the engine's list
        for bad in ("a,b", "a=b", "a/b", "a b", "a\nb", "a\tb", ""):
            with pytest.raises(ShareConfigError):
                share(name=bad)

    def test_mount_point_folder_rejects_unsafe_characters(self) -> None:
        for bad in ("/mnt/a,b", "/mnt/a=b", "/mnt/a b", "/mnt/$(x)", "/mnt/a\nb"):
            with pytest.raises(ShareConfigError):
                share(mount_point=bad)

    def test_read_only_by_default(self) -> None:
        # the frame reads photos from the share and never writes to it (the
        # converted copies live in the engine's cache; ADR 0015/0016)
        options = share().cifs_options()
        assert options[0] == "ro"

    def test_extra_options_come_after_ro(self) -> None:
        # mount.cifs lets the last of conflicting options win, so an explicit
        # rw in extra_options can still lift the read-only default
        options = share(extra_options=("rw", "noserverino")).cifs_options()
        assert options.index("ro") < options.index("rw")
        assert options[-1] == "noserverino"

    def test_smb_version_and_extra_options(self) -> None:
        config = share(smb_version="3.0", extra_options=("noserverino",))
        assert config.cifs_options() == [
            "ro",
            "iocharset=utf8",
            "guest",  # a guest share (no user) asks for a guest session
            "vers=3.0",
            "noserverino",
        ]

    def test_ip_host(self) -> None:
        assert share(host="192.168.1.50").host == "192.168.1.50"

    def test_share_with_folders(self) -> None:
        # the share may be a folder *inside* the share (a CIFS prefixpath):
        # the owner pastes what the file browser shows, e.g. an smb:// URL's
        # path below the server, spaces and diacritics and all
        config = share(share="zalohy/Fotky/Mamka/Mamka")
        assert config.source == "//nas.local/zalohy/Fotky/Mamka/Mamka"
        config = share(share="ZALOHY/Fotky/Rodinné/19-07-05 Šumava s rodiči")
        assert config.source == "//nas.local/ZALOHY/Fotky/Rodinné/19-07-05 Šumava s rodiči"

    def test_share_folder_punctuation(self) -> None:
        # the punctuation real folder names use survives validation
        share(share="photos/(2024) trip's & friends, vol. 2 + more @ home #1")


class TestUnsafeValues:
    @pytest.mark.parametrize(
        "field,value",
        [
            ("name", "a;rm"),
            ("name", "a b"),
            ("host", "nas;reboot"),
            ("host", "na/s"),
            ("share", "photos\n"),
            ("share", "a b"),
            ("iocharset", "utf8;x"),
        ],
    )
    def test_rejects_unsafe_component(self, field: str, value: str) -> None:
        with pytest.raises(ShareConfigError):
            share(**{field: value})

    @pytest.mark.parametrize(
        "value",
        [
            "photos/",  # an empty folder at the end
            "photos//more",  # an empty folder in the middle
            "photos/../etc",  # a path escape
            "photos/./x",
            "photos/%s",  # a systemd specifier
            "photos/a\nb",  # a line break ends the unit value
            "photos/a\tb",  # a control character
            "photos/ a",  # a leading space (the unit value is trimmed)
            "photos/a ",  # a trailing space
            "photos/a;b",  # shell metacharacters stay out of the unit
        ],
    )
    def test_rejects_unsafe_share_folders(self, value: str) -> None:
        with pytest.raises(ShareConfigError):
            share(share=value)

    @pytest.mark.parametrize(
        "mount_point",
        ["relative/path", "/mnt/../etc", "/mnt/phrame/", "/mnt/my share", "/mnt/$(x)"],
    )
    def test_rejects_unsafe_mount_point(self, mount_point: str) -> None:
        with pytest.raises(ShareConfigError):
            share(mount_point=mount_point)

    def test_rejects_password_with_newline(self) -> None:
        with pytest.raises(ShareConfigError):
            share(user="alice", password="bad\npassword")

    def test_rejects_user_with_equals(self) -> None:
        with pytest.raises(ShareConfigError):
            share(user="a=b")

    def test_rejects_negative_uid(self) -> None:
        with pytest.raises(ShareConfigError):
            share(uid=-1)

    def test_rejects_bad_smb_version(self) -> None:
        with pytest.raises(ShareConfigError):
            share(smb_version="9.9")

    def test_accepts_good_smb_versions(self) -> None:
        for version in ["NT1", "2.0", "3.0", "3.1.1"]:
            assert share(smb_version=version).smb_version == version


class TestFromDict:
    def test_builds(self) -> None:
        config = ShareConfig.from_dict(
            {
                "name": "family",
                "host": "nas.local",
                "share": "photos",
                "mount_point": "/mnt/phrame/family",
                "user": "alice",
                "password": "s3cret",
                "extra_options": "noserverino",
            }
        )
        assert config.user == "alice"
        assert config.extra_options == ("noserverino",)

    def test_rejects_unknown_key(self) -> None:
        with pytest.raises(ShareConfigError):
            ShareConfig.from_dict(
                {"name": "n", "host": "h", "share": "s", "mount_point": "/m", "bogus": 1}
            )

    def test_rejects_missing_required(self) -> None:
        with pytest.raises(ShareConfigError):
            ShareConfig.from_dict({"name": "n", "host": "h"})
