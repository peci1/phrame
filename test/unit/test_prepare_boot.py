"""Boot-partition preparation (``deploy/image/prepare_boot.py``).

The boot partition's ``user-data`` is generated from the fleet-config
repository (phrame-fleet-config, checked out gitignored at ``deploy/fleet/``):
``fleet.yml`` + ``devices/<hostname>.yml`` + the age-encrypted ``secrets/``.
These tests cover the pure logic -- the SSH key union and the generated
documents -- plus the orchestration in ``main()`` with the age decryption
stubbed out (the real ``age`` CLI is exercised on the build host, not here).
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
_GENERATOR = ROOT / "deploy" / "image" / "prepare_boot.py"
_PREPARE = ROOT / "deploy" / "image" / "prepare.sh"
_PREPARE_BOOT = ROOT / "deploy" / "image" / "prepare_boot.sh"
_PREPARE_ROOTFS = ROOT / "deploy" / "image" / "prepare_rootfs.sh"


def _load_generator() -> Any:
    spec = importlib.util.spec_from_file_location("prepare_boot", _GENERATOR)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


generator = _load_generator()

MINISIGN_PUB = "untrusted comment: minisign public key TEST\nRWTtestkey\n"

FLEET = {
    "sources": {"drive": {"key_file": "/var/lib/phrame/drive_key.json"}},
    "ssh_keys": ["ssh-ed25519 AAAAfleet owner@laptop"],
    "signing": {"minisign_pub": MINISIGN_PUB},
}
DEVICE = {
    "hostname": "phrame-test01",
    "ssh_keys": ["ssh-ed25519 AAAAdevice guest@laptop", "ssh-ed25519 AAAAfleet owner@laptop"],
    "sources": {"drive": {"folders": ["folderid123"]}},
}
BOOT = {
    "watchdog": True,
    "i2c": True,
    "display": {
        "hdmi_cvt": "1024 600 60 6 0 0 0",
        "hdmi_group": 2,
        "hdmi_mode": 87,
        "hdmi_drive": 1,
        "consoleblank": 0,
    },
}
DRIVE_KEY = '{\n  "type": "service_account",\n  "project_id": "p"\n}\n'


@pytest.fixture
def fleet_dir(tmp_path: Path) -> Path:
    fleet = tmp_path / "fleet"
    (fleet / "devices").mkdir(parents=True)
    (fleet / "secrets").mkdir()
    (fleet / "fleet.yml").write_text(yaml.safe_dump(FLEET))
    (fleet / "devices" / "phrame-test01.yml").write_text(yaml.safe_dump(DEVICE))
    return fleet


def _run_main(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> int:
    monkeypatch.setattr(generator, "resolve_identity", lambda: (None, False))
    secrets = {"drive_key.json.age": DRIVE_KEY}
    monkeypatch.setattr(
        generator,
        "decrypt_blob",
        lambda identity, blob: secrets[blob.name],
    )
    monkeypatch.setattr("sys.argv", ["prepare_boot.py", *argv])
    return generator.main()


class TestMergeSshKeys:
    def test_fleet_first_device_after_duplicates_dropped(self) -> None:
        assert generator.merge_ssh_keys(FLEET, DEVICE) == [
            "ssh-ed25519 AAAAfleet owner@laptop",
            "ssh-ed25519 AAAAdevice guest@laptop",
        ]

    def test_missing_lists_are_not_an_error(self) -> None:
        assert generator.merge_ssh_keys({}, {}) == []


class TestBuildUserData:
    def test_document_is_valid_and_complete(self) -> None:
        text = generator.build_user_data("phrame-test01", ["ssh-ed25519 AAAA k"], DRIVE_KEY)
        assert text.startswith("#cloud-config\n")
        doc = yaml.safe_load(text)
        assert doc["hostname"] == "phrame-test01"
        assert doc["prefer_fqdn"] is False
        assert doc["ssh_pwauth"] is False
        assert doc["ssh_authorized_keys"] == ["ssh-ed25519 AAAA k"]
        files = {entry["path"]: entry for entry in doc["write_files"]}
        # the Drive key lands where the engine config references it, unreadable
        # to anyone but the service user
        assert files[generator.DRIVE_KEY_PATH]["content"] == DRIVE_KEY
        assert files[generator.DRIVE_KEY_PATH]["permissions"] == "0600"
        assert files[generator.DRIVE_KEY_PATH]["owner"] == "phrame:phrame"
        # the admin account keeps passwordless sudo (no keyboard on a frame)
        assert files[generator.SUDOERS_PATH]["permissions"] == "0440"
        # without a trust anchor nothing is pinned; verify.sh falls back to the
        # repo copy instead
        assert generator.MINISIGN_PUB_PATH not in files

    def test_pinned_trust_anchor_lands_on_the_device(self) -> None:
        text = generator.build_user_data("phrame-test01", [], DRIVE_KEY, minisign_pub=MINISIGN_PUB)
        doc = yaml.safe_load(text)
        files = {entry["path"]: entry for entry in doc["write_files"]}
        anchor = files[generator.MINISIGN_PUB_PATH]
        assert anchor["content"] == MINISIGN_PUB
        # world-readable (minisign -p only needs to read it), root-owned
        assert anchor["permissions"] == "0644"
        assert anchor["owner"] == "root:root"


class TestBuildReposDropin:
    """The fleet config's repos: section becomes a systemd drop-in that
    overrides the repo pins in phrame-update.sh / phrame-bootstrap.sh."""

    def test_unset_repos_emit_nothing(self) -> None:
        assert generator.build_repos_dropin({}) is None
        assert generator.build_repos_dropin({"config_repo": "  "}) is None

    def test_every_key_maps_to_its_environment_variable(self) -> None:
        dropin = generator.build_repos_dropin(
            {
                "config_repo": "https://github.com/me/phrame.git",
                "config_version": "v2.0.0",
                "fleet_repo": "https://github.com/me/phrame-fleet-config.git",
                "fleet_version": "v1.2.0",
            }
        )
        assert dropin is not None
        assert dropin.startswith("# GENERATED FILE")
        assert "[Service]" in dropin
        assert 'Environment="PHRAME_CONFIG_REPO=https://github.com/me/phrame.git"' in dropin
        assert 'Environment="PHRAME_CONFIG_VERSION=v2.0.0"' in dropin
        assert (
            'Environment="PHRAME_FLEET_REPO=https://github.com/me/phrame-fleet-config.git"'
            in dropin
        )
        assert 'Environment="PHRAME_FLEET_VERSION=v1.2.0"' in dropin

    def test_values_are_whitespace_stripped(self) -> None:
        dropin = generator.build_repos_dropin({"config_repo": " https://x/y.git\n "})
        assert dropin is not None
        assert 'Environment="PHRAME_CONFIG_REPO=https://x/y.git"' in dropin

    def test_device_repos_override_fleet_per_key(self) -> None:
        merged = generator.merge_repos(
            {"repos": {"config_repo": "https://fleet/c.git", "fleet_version": "v1.0.0"}},
            {"repos": {"config_repo": "https://device/c.git"}},
        )
        assert merged == {
            "config_repo": "https://device/c.git",
            "fleet_version": "v1.0.0",
        }

    def test_dropins_land_on_both_pulling_units(self) -> None:
        dropin = generator.build_repos_dropin({"config_version": "v2.0.0"})
        assert dropin is not None
        text = generator.build_user_data(
            "phrame-test01", [], DRIVE_KEY, minisign_pub=MINISIGN_PUB, repos_dropin=dropin
        )
        files = {entry["path"]: entry for entry in yaml.safe_load(text)["write_files"]}
        for unit in generator.REPOS_DROPIN_UNITS:
            path = f"/etc/systemd/system/{unit}.d/{generator.REPOS_DROPIN_NAME}"
            assert path in files, f"the repo pin must reach {unit}"
            assert files[path]["content"] == dropin
            assert files[path]["permissions"] == "0644"
            assert files[path]["owner"] == "root:root"

    def test_without_repos_no_dropin_is_written(self) -> None:
        text = generator.build_user_data("phrame-test01", [], DRIVE_KEY, minisign_pub=MINISIGN_PUB)
        files = {entry["path"] for entry in yaml.safe_load(text)["write_files"]}
        assert not any(path.endswith(generator.REPOS_DROPIN_NAME) for path in files)


class TestBuildNetworkConfig:
    def test_wifi_document(self) -> None:
        doc = yaml.safe_load(generator.build_network_config("MyNet", "s3cret"))
        assert doc["version"] == 2
        wifi = doc["wifis"]["wlan0"]
        assert wifi["dhcp4"] is True
        # a frame with no matching network must still boot: provisioning AP
        assert wifi["optional"] is True
        assert wifi["access-points"] == {"MyNet": {"password": "s3cret"}}


class TestBootConfig:
    def test_lines_emitted_in_fixed_order(self) -> None:
        assert generator.build_config_lines(BOOT) == [
            "dtparam=watchdog=on",
            "dtparam=i2c_arm=on",
            "hdmi_cvt 1024 600 60 6 0 0 0",
            "hdmi_group=2",
            "hdmi_mode=87",
            "hdmi_drive=1",
            "consoleblank=0",
        ]

    def test_false_and_unset_keys_emit_nothing(self) -> None:
        assert generator.build_config_lines(
            {"watchdog": False, "i2c": False, "display": {"overlay": "vc4-fkms-v3d"}}
        ) == ["dtoverlay=vc4-fkms-v3d"]

    def test_config_lines_escape_hatch_is_appended_verbatim(self) -> None:
        lines = generator.build_config_lines(
            {"watchdog": True, "config_lines": ["dtparam=audio=off", "  "]}
        )
        assert lines == ["dtparam=watchdog=on", "dtparam=audio=off"]

    def test_device_overrides_merge_per_key(self) -> None:
        merged = generator.merge_boot(
            {"boot": {"watchdog": True, "display": {"hdmi_mode": 87, "hdmi_group": 2}}},
            {"boot": {"watchdog": False, "display": {"hdmi_mode": 4}}},
        )
        assert merged["watchdog"] is False
        assert merged["display"] == {"hdmi_mode": 4, "hdmi_group": 2}


class TestWriteConfigTxt:
    def _stock(self, tmp_path: Path) -> Path:
        (tmp_path / "config.txt").write_text(
            "# For more options see the Raspberry Pi documentation\n"
            "dtparam=i2c_arm=on\n"
            "enable_uart=1\n"
        )
        return tmp_path

    def test_block_is_appended_when_the_file_has_no_sections(self, tmp_path: Path) -> None:
        self._stock(tmp_path)
        generator.write_config_txt(tmp_path, ["dtparam=watchdog=on"])
        text = (tmp_path / "config.txt").read_text()
        assert "enable_uart=1" in text
        assert text.index("dtparam=watchdog=on") > text.index("enable_uart=1")
        assert text.count(generator.CONFIG_BEGIN) == 1

    def test_block_is_inserted_into_the_general_section(self, tmp_path: Path) -> None:
        # a stock Raspberry Pi config.txt ends inside the [pi4] section --
        # appending there would scope the lines to Pi 4 only
        (tmp_path / "config.txt").write_text(
            "# For more options see the Raspberry Pi documentation\n"
            "enable_uart=1\n"
            "\n"
            "[all]\n"
            "dtparam=i2c_arm=on\n"
            "\n"
            "[pi4]\n"
            "dtoverlay=vc4-fkms-v3d\n"
        )
        generator.write_config_txt(tmp_path, ["dtparam=watchdog=on"])
        text = (tmp_path / "config.txt").read_text()
        # general section content kept, block before the first section header
        assert text.index("enable_uart=1") < text.index(generator.CONFIG_BEGIN)
        assert text.index(generator.CONFIG_BEGIN) < text.index("[all]")
        assert text.index(generator.CONFIG_END) < text.index("[all]")
        # every section of the image's own config stays intact
        assert "dtparam=i2c_arm=on" in text
        assert "dtoverlay=vc4-fkms-v3d" in text
        assert text.count(generator.CONFIG_BEGIN) == 1
        # re-running with sections present converges instead of growing
        assert generator.write_config_txt(tmp_path, ["dtparam=watchdog=on"]) == (
            "config.txt block already up to date"
        )
        assert (tmp_path / "config.txt").read_text() == text

    def test_block_left_at_the_end_by_an_older_run_is_relocated(self, tmp_path: Path) -> None:
        stale = (
            "enable_uart=1\n"
            "\n"
            "[all]\n"
            f"{generator.CONFIG_BEGIN}\n"
            "dtparam=watchdog=on\n"
            f"{generator.CONFIG_END}\n"
        )
        (tmp_path / "config.txt").write_text(stale)
        result = generator.write_config_txt(tmp_path, ["dtparam=watchdog=on"])
        text = (tmp_path / "config.txt").read_text()
        assert result.startswith("managed")
        assert text.count(generator.CONFIG_BEGIN) == 1
        # the block now sits in the general section, not inside [all]
        assert text.index(generator.CONFIG_BEGIN) < text.index("[all]")

    def test_rerun_replaces_the_block_and_is_idempotent(self, tmp_path: Path) -> None:
        self._stock(tmp_path)
        generator.write_config_txt(tmp_path, ["dtoverlay=old"])
        first = generator.write_config_txt(tmp_path, ["dtparam=watchdog=on"])
        text = (tmp_path / "config.txt").read_text()
        assert "dtoverlay=old" not in text
        assert "dtparam=watchdog=on" in text
        assert first.startswith("managed")
        assert generator.write_config_txt(tmp_path, ["dtparam=watchdog=on"]) == (
            "config.txt block already up to date"
        )
        assert text.count(generator.CONFIG_BEGIN) == 1


class TestMain:
    def test_writes_user_data_only_without_wifi(
        self, tmp_path: Path, fleet_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        out = tmp_path / "boot"
        assert (
            _run_main(
                monkeypatch, ["phrame-test01", "--fleet-dir", str(fleet_dir), "--out-dir", str(out)]
            )
            == 0
        )
        assert (out / "user-data").is_file()
        assert not (out / "network-config").exists()
        doc = yaml.safe_load((out / "user-data").read_text())
        assert doc["hostname"] == "phrame-test01"
        assert doc["ssh_authorized_keys"] == [
            "ssh-ed25519 AAAAfleet owner@laptop",
            "ssh-ed25519 AAAAdevice guest@laptop",
        ]
        # fleet.yml's signing.minisign_pub is pinned onto the device (the
        # generator strips surrounding whitespace)
        files = {entry["path"]: entry for entry in doc["write_files"]}
        assert files[generator.MINISIGN_PUB_PATH]["content"] == MINISIGN_PUB.strip()
        # no repos: section -> no repo-pin drop-in
        assert not any(path.endswith(generator.REPOS_DROPIN_NAME) for path in files), (
            "the drop-in must not be written when repos: is unset"
        )

    def test_repos_section_pins_the_repos_via_dropins(
        self, tmp_path: Path, fleet_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fleet_file = fleet_dir / "fleet.yml"
        data = yaml.safe_load(fleet_file.read_text())
        data["repos"] = {
            "config_repo": "https://github.com/me/phrame.git",
            "fleet_version": "v1.2.0",
        }
        # the device may hold one frame back without touching the fleet default
        device_file = fleet_dir / "devices" / "phrame-test01.yml"
        device_data = yaml.safe_load(device_file.read_text())
        device_data["repos"] = {"config_version": "v2.0.0"}
        device_file.write_text(yaml.safe_dump(device_data))
        fleet_file.write_text(yaml.safe_dump(data))
        out = tmp_path / "boot"
        assert (
            _run_main(
                monkeypatch, ["phrame-test01", "--fleet-dir", str(fleet_dir), "--out-dir", str(out)]
            )
            == 0
        )
        doc = yaml.safe_load((out / "user-data").read_text())
        files = {entry["path"]: entry for entry in doc["write_files"]}
        for unit in generator.REPOS_DROPIN_UNITS:
            path = f"/etc/systemd/system/{unit}.d/{generator.REPOS_DROPIN_NAME}"
            assert path in files
            content = files[path]["content"]
            # fleet-wide keys plus the device's per-key override
            assert 'Environment="PHRAME_CONFIG_REPO=https://github.com/me/phrame.git"' in content
            assert 'Environment="PHRAME_CONFIG_VERSION=v2.0.0"' in content
            assert 'Environment="PHRAME_FLEET_VERSION=v1.2.0"' in content

    def test_fleet_without_signing_key_generates_without_anchor(
        self, tmp_path: Path, fleet_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fleet_file = fleet_dir / "fleet.yml"
        data = yaml.safe_load(fleet_file.read_text())
        del data["signing"]
        fleet_file.write_text(yaml.safe_dump(data))
        out = tmp_path / "boot"
        assert (
            _run_main(
                monkeypatch, ["phrame-test01", "--fleet-dir", str(fleet_dir), "--out-dir", str(out)]
            )
            == 0
        )
        doc = yaml.safe_load((out / "user-data").read_text())
        files = {entry["path"]: entry for entry in doc["write_files"]}
        assert generator.MINISIGN_PUB_PATH not in files

    def test_wifi_device_also_gets_network_config(
        self, tmp_path: Path, fleet_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        device = fleet_dir / "devices" / "phrame-test01.yml"
        data = yaml.safe_load(device.read_text())
        data["wifi"] = {"ssid": "MyNet"}
        device.write_text(yaml.safe_dump(data))
        (fleet_dir / "secrets" / "wifi-MyNet.psk.age").write_text("ciphertext")
        monkeypatch.setattr(generator, "resolve_identity", lambda: (None, False))
        monkeypatch.setattr(
            generator,
            "decrypt_blob",
            lambda identity, blob: (
                DRIVE_KEY if blob.name == "drive_key.json.age" else "the-passphrase\n"
            ),
        )
        monkeypatch.setattr(
            "sys.argv", ["prepare_boot.py", "phrame-test01", "--fleet-dir", str(fleet_dir)]
        )
        monkeypatch.chdir(tmp_path)
        assert generator.main() == 0
        net = yaml.safe_load((tmp_path / "network-config").read_text())
        assert net["wifis"]["wlan0"]["access-points"]["MyNet"]["password"] == "the-passphrase"
        # network-config is the single Wi-Fi artifact: the loose wifi-psk file
        # (the applier's old wifi.psk_file path) is gone, and the update
        # channel never touches Wi-Fi
        assert not (tmp_path / "wifi-psk").exists()

    def test_boot_section_manages_the_config_txt_block(
        self, tmp_path: Path, fleet_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fleet_file = fleet_dir / "fleet.yml"
        data = yaml.safe_load(fleet_file.read_text())
        data["boot"] = {"watchdog": True, "i2c": True}
        fleet_file.write_text(yaml.safe_dump(data))
        out = tmp_path / "boot"
        out.mkdir()
        (out / "config.txt").write_text("enable_uart=1\n")
        assert (
            _run_main(
                monkeypatch, ["phrame-test01", "--fleet-dir", str(fleet_dir), "--out-dir", str(out)]
            )
            == 0
        )
        text = (out / "config.txt").read_text()
        # the image's own config stays; the fleet's boot: lines land in the
        # generated block after it
        assert "enable_uart=1" in text
        assert "dtparam=watchdog=on" in text
        assert "dtparam=i2c_arm=on" in text
        assert text.count(generator.CONFIG_BEGIN) == 1

    def test_without_boot_section_config_txt_is_left_alone(
        self, tmp_path: Path, fleet_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        out = tmp_path / "boot"
        out.mkdir()
        (out / "config.txt").write_text("enable_uart=1\n")
        assert (
            _run_main(
                monkeypatch, ["phrame-test01", "--fleet-dir", str(fleet_dir), "--out-dir", str(out)]
            )
            == 0
        )
        assert (out / "config.txt").read_text() == "enable_uart=1\n"

    def test_unknown_hostname_fails(
        self, tmp_path: Path, fleet_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(SystemExit):
            _run_main(monkeypatch, ["phrame-nope", "--fleet-dir", str(fleet_dir)])

    def test_hostname_mismatch_fails(
        self, tmp_path: Path, fleet_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        device = fleet_dir / "devices" / "phrame-test01.yml"
        device.write_text("hostname: phrame-other\n")
        with pytest.raises(SystemExit):
            _run_main(
                monkeypatch,
                ["phrame-test01", "--fleet-dir", str(fleet_dir), "--out-dir", str(tmp_path)],
            )

    def test_missing_drive_key_blob_fails(
        self, tmp_path: Path, fleet_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _missing(identity: Any, blob: Path) -> str:
            raise SystemExit("missing secret")

        monkeypatch.setattr(generator, "resolve_identity", lambda: (None, False))
        monkeypatch.setattr(generator, "decrypt_blob", _missing)
        monkeypatch.setattr(
            "sys.argv",
            ["prepare_boot.py", "phrame-test01", "--fleet-dir", str(fleet_dir)],
        )
        with pytest.raises(SystemExit):
            generator.main()


class TestPrepareOrchestration:
    """``prepare.sh`` runs as the user; the halves elevate only where needed."""

    def test_prepare_sh_orchestrates_both_halves_without_sudo(self) -> None:
        text = _PREPARE.read_text()
        # full mode: rootfs first, then the boot half
        assert '"${HERE}/prepare_rootfs.sh" "${args[@]}"' in text
        assert '"${HERE}/prepare_boot.sh" "${args[@]}"' in text
        full = text.split("    full)")[-1]
        assert full.index("run_rootfs") < full.index("run_boot")
        # --tail/--live are rootfs-only by nature: they never call the boot half
        main_case = text.rsplit('case "${MODE}" in', 1)[1]
        rootfs_branch = main_case.split("    boot)")[0]
        assert "run_rootfs" in rootfs_branch
        assert "run_boot" not in rootfs_branch
        # prepare.sh itself never elevates: the rootfs half does it for itself
        # (the boot half must keep the caller's session for the keyring)
        assert 'sudo "${HERE}/prepare_rootfs.sh"' not in text
        # the old delegation flag is gone from the rootfs half
        assert "--gen-user-data" not in _PREPARE_ROOTFS.read_text()

    def test_rootfs_half_elevates_itself_when_not_root(self) -> None:
        text = _PREPARE_ROOTFS.read_text()
        # runs as the caller by default and elevates right where root starts
        # to matter; the guard variable keeps a re-exec loop impossible
        assert 'if [[ "${EUID}" -ne 0 && -z "${_PHRAME_ROOTFS_ELEVATED:-}" ]]; then' in text
        assert 'exec sudo -- "$0" "$@"' in text

    def test_boot_wrapper_defaults_to_the_boot_partition_inside_the_image(self) -> None:
        text = _PREPARE_BOOT.read_text()
        assert 'BOOT_DIR="${PHRAME_BOOT_DIR:-${IMAGE_ROOT}/boot/firmware}"' in text
        # generation happens in a staging directory (the keyring lookup needs
        # the caller's session), and only the copy into the partition elevates
        assert 'STAGE="$(mktemp -d)"' in text
        assert "trap 'rm -rf \"${STAGE}\"' EXIT" in text
        assert '--out-dir "${STAGE}"' in text
        assert 'sudo cp -R --preserve=mode,timestamps "${STAGE}/." "${BOOT_DIR}/"' in text

    def test_boot_wrapper_stages_and_copies_into_the_boot_partition(self, tmp_path: Path) -> None:
        # a stub engine proves the wrapper never points it at the boot
        # partition directly, and that the generated files land there
        image = tmp_path / "image"
        boot = image / "boot" / "firmware"
        boot.mkdir(parents=True)
        (boot / "config.txt").write_text("enable_uart=1\n")
        (image / "prepare_boot.sh").write_text(_PREPARE_BOOT.read_text())
        (image / "prepare_boot.py").write_text(
            "import sys, pathlib\n"
            "out = pathlib.Path(sys.argv[sys.argv.index('--out-dir') + 1])\n"
            "(out / 'user-data').write_text('OUT=' + str(out) + '\\n')\n"
            "(out / 'config.txt').write_text((out / 'config.txt').read_text() + 'GENERATED\\n')\n"
        )
        proc = subprocess.run(
            ["bash", str(image / "prepare_boot.sh"), str(image), "phrame-test01"],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr
        user_data = (boot / "user-data").read_text()
        assert user_data.startswith("OUT=")
        assert user_data[len("OUT=") :].strip() != str(boot)
        config = (boot / "config.txt").read_text()
        assert "enable_uart=1" in config
        assert "GENERATED" in config

    def test_boot_wrapper_refuses_an_unmounted_boot_partition(self, tmp_path: Path) -> None:
        # regression: without the boot partition mounted at <root>/boot/firmware
        # the wrapper used to create the directory and write a config.txt that
        # contained only the generated block. It must refuse instead, before the
        # engine runs, and fabricate nothing (the stub would happily succeed).
        image = tmp_path / "image"
        image.mkdir()
        (image / "prepare_boot.sh").write_text(_PREPARE_BOOT.read_text())
        (image / "prepare_boot.py").write_text("raise SystemExit('engine must not run')\n")
        proc = subprocess.run(
            ["bash", str(image / "prepare_boot.sh"), str(image), "phrame-test01"],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 1
        assert "no config.txt" in proc.stderr
        assert "engine must not run" not in proc.stderr
        assert not (image / "boot").exists()

    def test_tail_never_touches_the_boot_half(self, tmp_path: Path) -> None:
        # a non-root directory: prepare_rootfs.sh fails its sanity check, and
        # with set -e prepare.sh must stop there -- the boot half never runs
        # (its absence proves no age identity or fleet checkout was touched).
        # A sudo stub stands in for the real elevation: it just re-execs, so
        # the script runs unprivileged and must fail on the sanity check.
        import os

        stub = tmp_path / "bin"
        stub.mkdir()
        sudo_stub = stub / "sudo"
        # real sudo takes an optional "--" before the command; the stub strips
        # it and re-execs, so the script runs unprivileged
        sudo_stub.write_text('#!/bin/sh\n[ "$1" = "--" ] && shift\nexec "$@"\n')
        sudo_stub.chmod(0o755)
        proc = subprocess.run(
            ["bash", str(_PREPARE), "--tail", "/tmp/not-a-root"],
            capture_output=True,
            text=True,
            env=dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}"),
        )
        assert proc.returncode == 1
        assert "prepare_rootfs.sh: /tmp/not-a-root is not a root filesystem" in proc.stderr
        assert "prepare-boot" not in proc.stdout + proc.stderr

    def test_boot_mode_requires_a_hostname(self) -> None:
        proc = subprocess.run(
            ["bash", str(_PREPARE), "--boot-only", "/tmp/not-a-root"],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 2
        assert "hostname" in proc.stderr

    def test_boot_only_runs_the_boot_half_without_rootfs(self, tmp_path: Path) -> None:
        # the real boot half, stopped at its first check: an unknown hostname
        # dies in prepare_boot.py before anything is written, which also proves
        # the rootfs half never ran (no chroot, no root needed). The image root
        # needs a mounted boot partition (stock config.txt) to get that far.
        image = tmp_path / "image"
        boot = image / "boot" / "firmware"
        boot.mkdir(parents=True)
        (boot / "config.txt").write_text("# stock Raspberry Pi OS config\n")
        proc = subprocess.run(
            ["bash", str(_PREPARE), "--boot-only", str(image), "phrame-no-such-frame"],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 1
        assert "prepare-boot:" in proc.stderr
        assert "phrame-no-such-frame" in proc.stderr
        assert (boot / "config.txt").read_text() == "# stock Raspberry Pi OS config\n"

    def test_missing_image_root_is_a_usage_error(self) -> None:
        proc = subprocess.run(["bash", str(_PREPARE)], capture_output=True, text=True)
        assert proc.returncode == 2
        assert "usage" in proc.stderr
