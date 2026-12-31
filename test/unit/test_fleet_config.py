"""Fleet configuration applier (``deploy/fleet/apply_fleet_config.py``).

The applier reconciles a frame's centrally managed configuration (hostname,
Wi-Fi, photo sources) from ``deploy/fleet/fleet.yml`` +
``deploy/fleet/devices/<hostname>.yml``. These tests cover the pure logic --
the deep merge and the comment-preserving INI editing -- plus source
reconciliation against a temporary config.cfg. The hostname/Wi-Fi steps shell
out to ``hostnamectl``/``nmcli`` and are covered by the on-frame check, not
here.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
_APPLIER = ROOT / "deploy" / "fleet" / "apply_fleet_config.py"


def _load_applier() -> Any:
    spec = importlib.util.spec_from_file_location("apply_fleet_config", _APPLIER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


applier = _load_applier()


class TestDeepMerge:
    def test_device_overrides_fleet(self) -> None:
        merged = applier.deep_merge(
            {"hostname": "a", "sources": {"local": {"path": "/x"}}},
            {"hostname": "b"},
        )
        assert merged["hostname"] == "b"
        # untouched fleet keys survive
        assert merged["sources"]["local"]["path"] == "/x"

    def test_dicts_merge_recursively(self) -> None:
        merged = applier.deep_merge(
            {"sources": {"drive": {"key_file": "/k", "subfolders": True}}},
            {"sources": {"drive": {"subfolders": False}}},
        )
        assert merged["sources"]["drive"] == {"key_file": "/k", "subfolders": False}

    def test_lists_are_unioned_not_replaced(self) -> None:
        # a device file adds Drive folders on top of the fleet-wide ones
        merged = applier.deep_merge(
            {"sources": {"drive": {"folders": ["fleet-1"]}}},
            {"sources": {"drive": {"folders": ["device-1"]}}},
        )
        assert merged["sources"]["drive"]["folders"] == ["fleet-1", "device-1"]

    def test_list_union_is_idempotent(self) -> None:
        merged = applier.deep_merge(
            {"sources": {"drive": {"folders": ["a", "b"]}}},
            {"sources": {"drive": {"folders": ["b", "c"]}}},
        )
        assert merged["sources"]["drive"]["folders"] == ["a", "b", "c"]


class TestSetConfigKey:
    def test_replaces_value_in_place_and_keeps_comments(self) -> None:
        text = "# a comment\n[Sources]\n# another comment\nlocal_path=/old\nuse_local=1\n"
        out, changed = applier.set_config_key(text, "Sources", "local_path", "/new")
        assert changed
        assert "local_path=/new" in out
        assert "/old" not in out
        # comments and the other key are preserved
        assert "# a comment" in out and "# another comment" in out
        assert "use_local=1" in out

    def test_no_change_when_value_identical(self) -> None:
        text = "[Sources]\nlocal_path=/same\n"
        out, changed = applier.set_config_key(text, "Sources", "local_path", "/same")
        assert not changed
        assert out == text

    def test_adds_missing_key_into_existing_section(self) -> None:
        text = "[Sources]\nuse_local=1\n[Display]\ntty=1\n"
        out, changed = applier.set_config_key(text, "Sources", "local_path", "/p")
        assert changed
        # the new key lands in the Sources section, before [Display]
        assert out.index("local_path=/p") < out.index("[Display]")

    def test_adds_missing_section_at_end(self) -> None:
        text = "[Display]\ntty=1\n"
        out, changed = applier.set_config_key(text, "Sources", "use_drive", "1")
        assert changed
        assert "[Sources]" in out and "use_drive=1" in out


class TestReconcileSources:
    def _config(self, tmp_path: Path, body: str) -> Path:
        path = tmp_path / "config.cfg"
        path.write_text(body)
        return path

    def test_writes_local_and_drive(self, tmp_path: Path) -> None:
        path = self._config(tmp_path, "[Sources]\nuse_local=0\n")
        changed = applier.reconcile_sources(
            {
                "local": {"path": "/home/pi/photos-orig", "subfolders": True},
                "drive": {"key_file": "/k.json", "folders": ["fid1"], "subfolders": True},
            },
            path,
            dry_run=False,
        )
        assert changed
        text = path.read_text()
        assert "use_local=1" in text
        assert "local_path=/home/pi/photos-orig" in text
        assert "drive_key_file=/k.json" in text
        assert "drive_folders=fid1" in text
        assert "use_drive=1" in text

    def test_unions_existing_drive_folders(self, tmp_path: Path) -> None:
        # a folder the user added in the WebUI must survive a fleet push
        path = self._config(tmp_path, "[Sources]\ndrive_folders=user-added\nuse_drive=1\n")
        applier.reconcile_sources({"drive": {"folders": ["fleet-folder"]}}, path, dry_run=False)
        text = path.read_text()
        assert "user-added" in text and "fleet-folder" in text

    def test_idempotent(self, tmp_path: Path) -> None:
        path = self._config(tmp_path, "[Sources]\n")
        sources = {"local": {"path": "/p", "subfolders": True}}
        assert applier.reconcile_sources(sources, path, dry_run=False)
        before = path.read_text()
        # a second run finds nothing to change
        assert not applier.reconcile_sources(sources, path, dry_run=False)
        assert path.read_text() == before

    def test_missing_config_is_skipped(self, tmp_path: Path) -> None:
        path = tmp_path / "absent.cfg"
        assert not applier.reconcile_sources({"local": {"path": "/p"}}, path, False)

    def test_dry_run_does_not_write(self, tmp_path: Path) -> None:
        path = self._config(tmp_path, "[Sources]\n")
        before = path.read_text()
        applier.reconcile_sources({"local": {"path": "/p"}}, path, dry_run=True)
        assert path.read_text() == before


class TestShippedFiles:
    """The committed fleet files must parse and carry no secrets."""

    def test_fleet_yml_parses(self) -> None:
        import yaml

        fleet = yaml.safe_load((ROOT / "deploy" / "fleet" / "fleet.yml").read_text())
        assert "sources" in fleet
        assert fleet["sources"]["drive"]["key_file"].endswith("drive_key.json")

    def test_device_files_parse_and_have_hostname(self) -> None:
        import yaml

        devices = ROOT / "deploy" / "fleet" / "devices"
        files = sorted(devices.glob("*.yml"))
        assert files, "expected at least one device file"
        for file in files:
            data = yaml.safe_load(file.read_text()) or {}
            assert data.get("hostname"), f"{file.name} has no hostname"
            assert file.stem == data["hostname"], f"{file.name} must be named after its hostname"

    def test_no_secrets_in_fleet_files(self) -> None:
        for file in list((ROOT / "deploy" / "fleet").rglob("*.yml")):
            text = file.read_text()
            # a psk_file *path* is fine; an actual passphrase/key value is not
            assert "password:" not in text.lower(), f"{file.name} carries a password"
            assert "BEGIN PRIVATE KEY" not in text, f"{file.name} carries a key"
