#!/usr/bin/env python3
"""Apply the fleet configuration of one frame (per-device + fleet-wide).

The fleet configuration lives in its own repository (phrame-fleet-config),
checked out (gitignored) at ``deploy/fleet/`` next to this script: the
applier ships with the code repository, the configuration data does not.
It reaches a frame through the update channel (``deploy/device/phrame-update.sh``
runs this after installing an update, and ``phrame-bootstrap.sh`` on first
boot) or is applied from the image build. A frame is identified by its
hostname: ``fleet.yml`` holds the fleet-wide defaults and
``devices/<hostname>.yml`` the per-device overrides.

What is applied (idempotently):

* **hostname** -- ``hostnamectl set-hostname`` when it differs.
* **photo sources** -- reconciled into the engine's ``config.cfg``:
  the local folder and the centrally managed Drive folders. User-added
  sources are preserved: Drive folders are *unioned* (centrally managed
  folders are appended, existing ones -- including ones the user added in the
  WebUI -- are never removed).

Wi-Fi is deliberately *not* applied here: it is a provisioning-time concern
(the boot partition's ``network-config`` is consumed by cloud-init once, at
first boot). This signed channel must never rotate passphrases -- the fleet
repo holds only age ciphertext and a frame has no decryption identity -- so
the applier touches no networking.

Secrets never live here: the Drive service-account key is referenced by
path (``sources.drive.key_file``) and placed on the device at imaging time.

usage: apply_fleet_config.py [--hostname NAME] [--fleet-dir DIR] [--config PATH] [--dry-run]
"""

from __future__ import annotations

import argparse
import configparser
import re
import subprocess
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - the image recipe installs python3-yaml
    sys.exit("apply_fleet_config.py: PyYAML is required (apt install python3-yaml)")

# The fleet-config checkout sits next to this script (deploy/fleet/); override
# it with --fleet-dir to apply configuration from somewhere else.
FLEET_DIR = Path(__file__).resolve().parent / "fleet"
CONFIG_PATH = Path("/var/lib/phrame/config/config.cfg")


def log(message: str) -> None:
    print(f"fleet-config: {message}")


# --- deep merge ---------------------------------------------------------------


def deep_merge(base: dict, override: dict) -> dict:
    """``override`` on top of ``base``; dicts merge, lists concatenate.

    Drive folders and any other list are *unioned* so a device file adds to
    the fleet-wide list instead of replacing it (centrally managed folders and
    device-specific folders both apply).
    """
    result = dict(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        elif key in result and isinstance(result[key], list) and isinstance(value, list):
            seen = list(result[key])
            for item in value:
                if item not in seen:
                    seen.append(item)
            result[key] = seen
        else:
            result[key] = value
    return result


# --- INI line editing (preserves comments) -----------------------------------


_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_KEY_RE = re.compile(r"^\s*([A-Za-z0-9_]+)\s*=")


def set_config_key(text: str, section: str, key: str, value: str) -> tuple[str, bool]:
    """Set ``key`` in ``section`` of INI ``text`` by line editing.

    Replaces the value in place when the key exists (keeping its comments and
    position); appends it at the end of the section when it does not. Returns
    the new text and whether anything changed.
    """
    lines = text.splitlines()
    in_section = False
    # index of the target section's header; only read once the section was
    # found (the insert branch), so a plain int init is safe
    section_last = 0
    for index, line in enumerate(lines):
        match = _SECTION_RE.match(line)
        if match:
            if in_section:
                break  # the section ended
            in_section = match.group(1) == section
            section_last = index
            continue
        if in_section:
            key_match = _KEY_RE.match(line)
            if key_match and key_match.group(1) == key:
                new_line = f"{key}={value}"
                if lines[index] != new_line:
                    lines[index] = new_line
                    return "\n".join(lines) + "\n", True
                return text, False
    if not in_section:
        # the section does not exist yet: append it at the end
        lines.append(f"[{section}]")
        lines.append(f"{key}={value}")
        return "\n".join(lines) + "\n", True
    # the section exists but the key does not: insert it at the section's end
    lines.insert(section_last + 1, f"{key}={value}")
    return "\n".join(lines) + "\n", True


# --- applying the individual parts -------------------------------------------


def run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def apply_hostname(hostname: str | None, dry_run: bool) -> None:
    if not hostname:
        return
    current = run(["hostname"], check=False).stdout.strip()
    if current == hostname:
        log(f"hostname already {hostname}")
        return
    log(f"hostname {current} -> {hostname}")
    if not dry_run:
        result = run(["hostnamectl", "set-hostname", hostname], check=False)
        if result.returncode != 0:
            log(f"hostnamectl failed ({result.stderr.strip()}); continuing")


def reconcile_sources(sources: dict, config_path: Path, dry_run: bool) -> bool:
    """Write the centrally managed sources into the engine config.cfg.

    Returns True when the file changed.
    """
    if not sources:
        return False
    if not config_path.is_file():
        log(f"no {config_path} yet (the application is not installed); skipping sources")
        return False
    text = config_path.read_text()
    changed = False

    local = sources.get("local") or {}
    if local:
        path = local.get("path")
        if path:
            text, ch = set_config_key(text, "Sources", "use_local", "1")
            changed |= ch
            text, ch = set_config_key(text, "Sources", "local_path", str(path))
            changed |= ch
            text, ch = set_config_key(
                text,
                "Sources",
                "local_subfolders",
                "1" if local.get("subfolders", True) else "0",
            )
            changed |= ch

    drive = sources.get("drive") or {}
    if drive:
        key_file = drive.get("key_file")
        folders = drive.get("folders") or []
        if key_file:
            text, ch = set_config_key(text, "Sources", "drive_key_file", str(key_file))
            changed |= ch
        text, ch = set_config_key(
            text,
            "Sources",
            "drive_subfolders",
            "1" if drive.get("subfolders", True) else "0",
        )
        changed |= ch
        if folders:
            # Union with what is already configured: user-added folders (and
            # folders from a previous release) are never removed.
            parser = configparser.ConfigParser()
            parser.read_string(text)
            current = [
                f.strip()
                for f in parser.get("Sources", "drive_folders", fallback="").split(",")
                if f.strip()
            ]
            merged = list(current)
            for folder in folders:
                folder = str(folder)
                if folder not in merged:
                    merged.append(folder)
            text, ch = set_config_key(text, "Sources", "drive_folders", ",".join(merged))
            changed |= ch
        if folders or key_file:
            text, ch = set_config_key(text, "Sources", "use_drive", "1")
            changed |= ch

    if not changed:
        log("sources already up to date")
        return False
    if dry_run:
        log("sources: would update config.cfg")
        return True
    config_path.write_text(text)
    log("sources: config.cfg updated")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="apply the fleet configuration")
    parser.add_argument("--hostname", help="device hostname (default: the current one)")
    parser.add_argument(
        "--fleet-dir",
        type=Path,
        default=FLEET_DIR,
        help="fleet configuration directory (default: the deploy/fleet checkout)",
    )
    parser.add_argument("--config", type=Path, default=CONFIG_PATH, help="engine config.cfg path")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    hostname = args.hostname or run(["hostname"], check=False).stdout.strip()
    fleet_file = args.fleet_dir / "fleet.yml"
    device_file = args.fleet_dir / "devices" / f"{hostname}.yml"

    fleet: dict = {}
    if fleet_file.is_file():
        fleet = yaml.safe_load(fleet_file.read_text()) or {}
    device: dict = {}
    if device_file.is_file():
        device = yaml.safe_load(device_file.read_text()) or {}
    else:
        log(f"no device file {device_file.name}; applying fleet defaults only")

    config = deep_merge(fleet, device)

    apply_hostname(config.get("hostname"), args.dry_run)
    sources_changed = reconcile_sources(config.get("sources") or {}, args.config, args.dry_run)

    if sources_changed and not args.dry_run:
        # the engine reads config.cfg at start; a source change needs a restart
        # to take effect (the index re-syncs from the new sources).
        run(["systemctl", "try-restart", "phrame-engine.service"], check=False)
        log("restarted phrame-engine.service to pick up the sources")

    log("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
