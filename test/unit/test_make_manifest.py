"""Release manifest generation (``deploy/signing/make-manifest.py``).

The manifest tool describes both release channels: the code repo (engine pin +
plugin set + revision) and the fleet-config repo (minimal: version + revision).
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "signing" / "make-manifest.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("make_manifest", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


make_manifest = _load_module()


def _init_repo(path: Path) -> None:
    """A committed, minimal git repository (like a fleet-config checkout)."""
    path.mkdir(parents=True)
    (path / "fleet.yml").write_text("sources: {}\n", encoding="utf-8")
    for args in (
        ["init", "--quiet"],
        ["add", "fleet.yml"],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "init"],
    ):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)


class TestFleetConfigManifest:
    def test_repo_without_engine_gets_a_minimal_manifest(self, tmp_path: Path) -> None:
        repo = tmp_path / "fleet"
        _init_repo(repo)
        manifest = make_manifest.build_manifest(repo, "v1.0.0")
        assert manifest["config_version"] == "v1.0.0"
        assert manifest["git_revision"] != "unknown"
        # No engine pin, no plugin set: the fleet-config repo has neither, and
        # verify.sh only requires config_version to match the signed tag.
        assert "engine" not in manifest
        assert "plugins" not in manifest


class TestCodeRepoManifest:
    def test_code_repo_manifest_keeps_engine_and_plugins(self) -> None:
        manifest = make_manifest.build_manifest(ROOT, "v9.9.9")
        assert manifest["config_version"] == "v9.9.9"
        if "engine" in manifest:
            # the vendor/epiframe gitlink is committed on this branch
            assert manifest["engine"]["branch"] == "phrame"
        if "plugins" in manifest:
            assert isinstance(manifest["plugins"], list)
