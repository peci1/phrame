"""Boot-file generation (``deploy/image/generate_user_data.py``).

The boot partition's ``user-data`` is generated from the fleet-config
repository (phrame-fleet-config, checked out gitignored at ``deploy/fleet/``):
``fleet.yml`` + ``devices/<hostname>.yml`` + the age-encrypted ``secrets/``.
These tests cover the pure logic -- the SSH key union and the generated
documents -- plus the orchestration in ``main()`` with the age decryption
stubbed out (the real ``age`` CLI is exercised on the build host, not here).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
_GENERATOR = ROOT / "deploy" / "image" / "generate_user_data.py"


def _load_generator() -> Any:
    spec = importlib.util.spec_from_file_location("generate_user_data", _GENERATOR)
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
    monkeypatch.setattr("sys.argv", ["generate_user_data.py", *argv])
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


class TestBuildNetworkConfig:
    def test_wifi_document(self) -> None:
        doc = yaml.safe_load(generator.build_network_config("MyNet", "s3cret"))
        assert doc["version"] == 2
        wifi = doc["wifis"]["wlan0"]
        assert wifi["dhcp4"] is True
        # a frame with no matching network must still boot: provisioning AP
        assert wifi["optional"] is True
        assert wifi["access-points"] == {"MyNet": {"password": "s3cret"}}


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
            "sys.argv", ["generate_user_data.py", "phrame-test01", "--fleet-dir", str(fleet_dir)]
        )
        monkeypatch.chdir(tmp_path)
        assert generator.main() == 0
        net = yaml.safe_load((tmp_path / "network-config").read_text())
        assert net["wifis"]["wlan0"]["access-points"]["MyNet"]["password"] == "the-passphrase"
        # the applier's wifi.psk_file reference resolves on the device
        assert (tmp_path / "wifi-psk").read_text() == "the-passphrase\n"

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
            ["generate_user_data.py", "phrame-test01", "--fleet-dir", str(fleet_dir)],
        )
        with pytest.raises(SystemExit):
            generator.main()
