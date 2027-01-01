"""Regression tests for the revived repository layout.

The 2026-12 revival introduced the product-layer directories (see
``docs/architecture.md``); the original daemons -- once kept under ``legacy/`` --
are gone from the tree entirely, since the fleet is reflashed and nothing
migrates from them (ADR 0012). These tests keep the structure honest so a later
refactor cannot silently undo it.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PRODUCT_DIRS = [
    "deploy/image",
    "deploy/ansible",
    "deploy/signing",
    "provision/phrame_provision",
    "provision/templates",
    "power",
    "input",
    "plugins/phrame_common",
    "plugins/phrame_captions",
    "plugins/phrame_ordering",
    "smb/phrame_smb",
    "vendor/epiframe",  # the engine submodule (the fork's `phrame` branch)
    "docs/adr",
    "test/unit",
    "test/contract",
    "test/fixtures",
    "test/hit",
    "test/manual",
]

# the ordering plugin is the first real product-layer plugin; pin its shape
ORDERING_FILES = [
    "plugins/phrame_ordering/__init__.py",
    "plugins/phrame_ordering/_plugin.py",
    "plugins/phrame_ordering/policy.py",
    "plugins/phrame_ordering/weights.py",
    "plugins/phrame_ordering/window.py",
    "plugins/phrame_ordering/config.cfg",
    "plugins/phrame_ordering/default/config.default",
]

CAPTION_FILES = [
    "plugins/phrame_captions/__init__.py",
    "plugins/phrame_captions/_plugin.py",
    "plugins/phrame_captions/caption.py",
    "plugins/phrame_captions/style.py",
    "plugins/phrame_captions/config.cfg",
    "plugins/phrame_captions/default/config.default",
]

SMB_FILES = [
    "smb/phrame_smb/__init__.py",
    "smb/phrame_smb/config.py",
    "smb/phrame_smb/credentials.py",
    "smb/phrame_smb/unit.py",
]

POWER_FILES = [
    "power/phrame_power/__init__.py",
    "power/phrame_power/switch.py",
    "power/phrame_power/daemon.py",
    "power/phrame_power/__main__.py",
    "power/phrame_power/phrame-power.service",
]

INPUT_FILES = [
    "input/phrame_input/__init__.py",
    "input/phrame_input/actions.py",
    "input/phrame_input/profile.py",
    "input/phrame_input/routing.py",
    "input/phrame_input/daemon.py",
    "input/phrame_input/backend.py",
    "input/profile.example.yaml",
]

PROVISION_FILES = [
    "provision/phrame_provision/__init__.py",
    "provision/phrame_provision/operations.py",
    "provision/phrame_provision/state.py",
]

# the Ansible system-state manager (ADR 0023), the image recipe and the
# release signing
DEPLOY_FILES = [
    "deploy/ansible/site.yml",
    "deploy/ansible/inventory/localhost.ini",
    "deploy/ansible/group_vars/phrame_frames.yml",
    "deploy/ansible/tasks/image_chroot.yml",
    "deploy/ansible/tasks/image_chroot_teardown.yml",
    "deploy/ansible/roles/base/tasks/main.yml",
    "deploy/ansible/roles/base/tasks/packages.yml",
    "deploy/ansible/roles/base/tasks/image-bootstrap.yml",
    "deploy/ansible/roles/tweaks/tasks/main.yml",
    "deploy/ansible/roles/tweaks/tasks/sd-budget.yml",
    "deploy/ansible/roles/boot/tasks/main.yml",
    "deploy/ansible/roles/boot/tasks/console-heal.yml",
    "deploy/ansible/roles/boot/tasks/i2c-arm.yml",
    "deploy/ansible/roles/network/tasks/main.yml",
    "deploy/ansible/roles/users/tasks/main.yml",
    "deploy/ansible/roles/watchdog/tasks/main.yml",
    "deploy/ansible/roles/trim/tasks/main.yml",
    "deploy/ansible/roles/trim/vars/main.yml",
    "deploy/ansible/roles/phrame/tasks/main.yml",
    "deploy/ansible/roles/updates/tasks/main.yml",
    "deploy/ansible/roles/release/tasks/main.yml",
    "deploy/ansible/roles/release/tasks/install.yml",
    "deploy/ansible/roles/release/tasks/link.yml",
    "deploy/ansible/roles/release/tasks/units.yml",
    "deploy/ansible/roles/release/tasks/services.yml",
    "deploy/ansible/roles/fleet/tasks/main.yml",
    "deploy/image/README.md",
    "deploy/image/partitions.txt",
    "deploy/image/prepare.sh",
    "deploy/image/prepare_boot.py",
    "deploy/image/prepare_boot.sh",
    "deploy/image/prepare_rootfs.sh",
    "deploy/device/setup.sh",
    "deploy/signing/verify.sh",
    "deploy/signing/make-manifest.py",
    "deploy/signing/sign-release.sh",
    "deploy/signing/README.md",
]

COMMON_FILES = [
    "plugins/phrame_common/__init__.py",
    "plugins/phrame_common/event.py",
    "plugins/phrame_common/dates.py",
]

TOP_LEVEL_FILES = ["README.md", "LICENSE", "pyproject.toml", ".gitignore"]

DOCS_FILES = [
    "docs/requirements.md",
    "docs/architecture.md",
    "docs/build-image.md",
    "docs/deploy.md",
    "docs/operations.md",
    "docs/adr/README.md",
]


def test_product_layout_exists() -> None:
    missing = [rel for rel in PRODUCT_DIRS if not (ROOT / rel).is_dir()]
    assert not missing, f"missing directories: {missing}"


def test_ordering_plugin_shape() -> None:
    missing = [rel for rel in ORDERING_FILES if not (ROOT / rel).is_file()]
    assert not missing, f"missing ordering plugin files: {missing}"


def test_caption_plugin_shape() -> None:
    missing = [rel for rel in CAPTION_FILES if not (ROOT / rel).is_file()]
    assert not missing, f"missing captions plugin files: {missing}"


def test_smb_package_shape() -> None:
    missing = [rel for rel in SMB_FILES if not (ROOT / rel).is_file()]
    assert not missing, f"missing SMB package files: {missing}"


def test_power_package_shape() -> None:
    missing = [rel for rel in POWER_FILES if not (ROOT / rel).is_file()]
    assert not missing, f"missing power package files: {missing}"


def test_input_package_shape() -> None:
    missing = [rel for rel in INPUT_FILES if not (ROOT / rel).is_file()]
    assert not missing, f"missing input package files: {missing}"


def test_provision_package_shape() -> None:
    missing = [rel for rel in PROVISION_FILES if not (ROOT / rel).is_file()]
    assert not missing, f"missing provision package files: {missing}"


def test_deploy_layer_shape() -> None:
    missing = [rel for rel in DEPLOY_FILES if not (ROOT / rel).is_file()]
    assert not missing, f"missing deployment files: {missing}"


def test_common_plugin_logic_exists() -> None:
    missing = [rel for rel in COMMON_FILES if not (ROOT / rel).is_file()]
    assert not missing, f"missing shared plugin logic: {missing}"


def test_top_level_files_exist() -> None:
    missing = [rel for rel in TOP_LEVEL_FILES if not (ROOT / rel).is_file()]
    assert not missing, f"missing top-level files: {missing}"


def test_docs_exist() -> None:
    missing = [rel for rel in DOCS_FILES if not (ROOT / rel).is_file()]
    assert not missing, f"missing docs: {missing}"


def test_retired_code_left_the_root() -> None:
    for rel in [
        "slideshow.py",
        "poweroff_switch.py",
        "touchphat-control.py",
        "touchscreen-control.py",
        "rpc",
        "datasources",
        "photo_processing",
        "watch",
        "connection_info.py",
    ]:
        assert not (ROOT / rel).exists(), f"retired path still at root: {rel}"


def test_fim_probe_is_manual() -> None:
    assert (ROOT / "test/manual/fim_client.py").is_file()
    assert not (ROOT / "fim_client.py").exists()


def test_google_client_secret_is_untracked() -> None:
    """The committed OAuth secret must never return to the git index."""
    try:
        out = subprocess.run(
            ["git", "ls-files"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):  # not a checkout
        return
    offenders = [line for line in out.splitlines() if line.endswith("client_secret.json")]
    assert not offenders, f"client secrets tracked in git: {offenders}"
