#!/usr/bin/env python3
"""Prepare the boot-partition files for one frame from the fleet config.

The boot partition's ``user-data`` (and optionally ``network-config``) are
**generated**, never hand-edited, and its ``config.txt`` keeps everything the
base image shipped except one generated, marker-delimited block in the file's
general section (before any ``[section]`` header) -- the ``boot:`` section
(the firmware watchdog overlay, the I2C bus and the panel/display timing) --
so no boot-partition file is edited by hand.
Everything comes from the fleet-config repository (phrame-fleet-config,
checked out gitignored at ``deploy/fleet/``):

* ``fleet.yml``             -- fleet-wide defaults, including the owner SSH
                               keys, the release trust anchor
                               (``signing.minisign_pub``), the optional repo
                               pin (``repos:``, written as a systemd drop-in)
                               and the boot hardware settings (``boot:``);
* ``devices/<hostname>.yml`` -- the frame's file: hostname, extra SSH keys,
                               the Wi-Fi network (optional), and per-key
                               overrides of ``repos:`` and ``boot:``;
* ``secrets/drive_key.json.age``    -- the fleet-wide Drive service-account
                               key, age-encrypted;
* ``secrets/wifi-<ssid>.psk.age``   -- a Wi-Fi passphrase, age-encrypted
                               (only decrypted when the device file sets
                               ``wifi.ssid``).

Only the ciphertext is committed; the plaintext exists just long enough to
be embedded into the generated files. Decryption needs the fleet age
identity, in this order of preference:

1. ``PHRAME_AGE_KEY`` -- either the literal ``AGE-SECRET-KEY-...`` string
   or a path to an age identity file;
2. the system keyring: ``secret-tool lookup service phrame item
   fleet-age-key`` (unlocked with the desktop login; see the fleet-config
   repository README for how to store it).

The generated ``user-data`` replaces the old hand-edited template
(``user-data.example.yaml``): a parse error in hand-written YAML once left a
frame with no SSH key and no per-device files, silently. Generation removes
that failure class -- regenerate instead of editing.

Copy the output (``user-data``, and ``network-config`` when generated) to
the boot partition of the flashed card under exactly those names; the
``config.txt`` block is managed in place on the boot partition. See
``docs/build-image.md``.

usage: prepare_boot.py <hostname> [--fleet-dir DIR] [--out-dir DIR]

Usually invoked through the prepare_boot.sh wrapper (which defaults the output
directory to the boot partition of a mounted image); prepare.sh runs it after
prepare_rootfs.sh for a full image preparation.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - same requirement as the applier
    sys.exit("prepare_boot.py: PyYAML is required (apt install python3-yaml)")

# The fleet-config checkout sits two levels up from deploy/image/ (deploy/fleet/).
FLEET_DIR = Path(__file__).resolve().parents[1] / "fleet"

# Where the generated pieces land on the device (cloud-init write_files).
DRIVE_KEY_PATH = "/var/lib/phrame/drive_key.json"
SUDOERS_PATH = "/etc/sudoers.d/010-admin-nopasswd"
# The pinned release trust anchor; deploy/signing/verify.sh prefers this over
# the public key shipped in the code repository (docs/deploy.md).
MINISIGN_PUB_PATH = "/etc/phrame/minisign.pub"
# The repos: section becomes a systemd drop-in on the two units that pull the
# repos, so a fleet can point its frames at forks (docs/deploy.md).
REPOS_DROPIN_NAME = "10-fleet-repos.conf"
REPOS_DROPIN_UNITS = ("phrame-update.service", "phrame-bootstrap.service")

# fleet.yml repos: keys in drop-in order: key -> the environment variable the
# updater/bootstrap scripts read (phrame-update.sh header).
_REPO_ENV: tuple[tuple[str, str], ...] = (
    ("config_repo", "PHRAME_CONFIG_REPO"),
    ("config_version", "PHRAME_CONFIG_VERSION"),
    ("fleet_repo", "PHRAME_FLEET_REPO"),
    ("fleet_version", "PHRAME_FLEET_VERSION"),
)

KEYRING_SERVICE = "phrame"
KEYRING_ITEM = "fleet-age-key"

# The generated block inside the boot partition's config.txt: everything
# between the markers is replaced on every run, everything outside is the
# image's own config and is kept untouched. config.txt is ini-like -- the
# general section is everything before the first ``[section]`` header and the
# block goes there (see write_config_txt).
CONFIG_BEGIN = (
    "# BEGIN phrame boot config -- generated; edit the fleet config's boot: section, not this file"
)
CONFIG_END = "# END phrame boot config"

# An ini-style section header in config.txt (``[all]``, ``[pi4]``, ``[cm5]``
# ...): opens a section that applies only to the listed models.
_SECTION_HEADER = re.compile(r"^\s*\[[^\]]+\]")

# boot.display keys in emission order: key -> the config.txt line it becomes.
# A key that is unset (or empty) emits no line.
_DISPLAY_LINES: tuple[tuple[str, str], ...] = (
    ("overlay", "dtoverlay={value}"),
    ("hdmi_cvt", "hdmi_cvt {value}"),
    ("hdmi_group", "hdmi_group={value}"),
    ("hdmi_mode", "hdmi_mode={value}"),
    ("hdmi_drive", "hdmi_drive={value}"),
    ("consoleblank", "consoleblank={value}"),
)


def log(message: str) -> None:
    print(f"prepare-boot: {message}")


def die(message: str) -> None:
    print(f"prepare-boot: {message}", file=sys.stderr)
    sys.exit(1)


# --- age identity -------------------------------------------------------------


def _write_temp_identity(content: str) -> Path:
    """Write an identity to a 0600 temp file the caller must delete."""
    fd, name = tempfile.mkstemp(prefix="phrame-age-", suffix=".key")
    with os.fdopen(fd, "w") as handle:
        handle.write(content)
    os.chmod(name, 0o600)
    return Path(name)


def resolve_identity() -> tuple[Path | None, bool]:
    """Return ``(identity path, is_temporary)``, or ``(None, False)``.

    ``PHRAME_AGE_KEY`` may hold the literal key (so it works in CI and headless
    builds) or a path to an identity file. Without it, fall back to the system
    keyring. A temporary file (written from the env literal or the keyring)
    must be deleted by the caller; a file the user owns is left alone.
    """
    env = os.environ.get("PHRAME_AGE_KEY", "").strip()
    if env:
        if env.startswith("AGE-SECRET-KEY-"):
            return _write_temp_identity(env + "\n"), True
        path = Path(env).expanduser()
        if not path.is_file():
            die(f"PHRAME_AGE_KEY points at a missing file: {path}")
        return path, False
    try:
        result = subprocess.run(
            ["secret-tool", "lookup", "service", KEYRING_SERVICE, "item", KEYRING_ITEM],
            check=True,
            capture_output=True,
            text=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None, False
    if not result.stdout.strip():
        return None, False
    return _write_temp_identity(result.stdout), True


def decrypt_blob(identity: Path | None, blob: Path) -> str:
    """Decrypt one ``.age`` blob with the fleet identity; return the plaintext.

    The plaintext only ever travels through this process's memory and the
    generated output -- never to a file on the build host.
    """
    if not blob.is_file():
        die(
            f"missing encrypted secret {blob}\n"
            "  create it as described in the fleet-config repository README "
            "(age -r <recipient> -o <blob> <plaintext>)"
        )
    cmd = ["age", "-d"]
    # Both inputs go in through descriptors, not as paths age must open:
    # confined age builds (notably the snap, which sees neither /tmp nor
    # paths without a connected interface) cannot open files by name. The
    # identity is passed as an inherited fd (/proc/self/fd/N), the blob on
    # stdin ("-").
    pass_fds: tuple[int, ...] = ()
    if identity is not None:
        identity_fd = os.open(str(identity), os.O_RDONLY)
        pass_fds = (identity_fd,)
        cmd += ["-i", f"/proc/self/fd/{identity_fd}"]
    cmd += ["-"]
    try:
        result = subprocess.run(
            cmd, input=blob.read_bytes(), capture_output=True, pass_fds=pass_fds
        )
    except FileNotFoundError:
        die("the age CLI is not installed (apt install age); it is needed to decrypt secrets/")
    finally:
        for fd in pass_fds:
            os.close(fd)
    if result.returncode != 0:
        detail = result.stderr.decode(errors="replace").strip() or "age failed"
        die(
            f"could not decrypt {blob.name}: {detail}\n"
            "  is the fleet age identity correct (PHRAME_AGE_KEY / keyring)?"
        )
    return result.stdout.decode()


# --- building the files ----------------------------------------------------------


def merge_ssh_keys(fleet: dict, device: dict) -> list[str]:
    """Fleet keys first, then the device's own; duplicates dropped, order kept."""
    keys: list[str] = []
    for source in (fleet, device):
        for key in source.get("ssh_keys") or []:
            key = str(key).strip()
            if key and key not in keys:
                keys.append(key)
    return keys


def merge_repos(fleet: dict, device: dict) -> dict:
    """Fleet-wide ``repos:`` with the device's own layered on top, per key."""
    return _deep_merge(fleet.get("repos") or {}, device.get("repos") or {})


def build_repos_dropin(repos: dict) -> str | None:
    """The systemd drop-in overriding the repos the frame pulls, or ``None``.

    The env vars override the scripts' defaults (upstream's public repos) in
    both ``phrame-update.sh`` and ``phrame-bootstrap.sh`` -- a fleet pins its
    own forks (or a held-back tag) here, once, at imaging time. Not secret:
    URLs and tag names only.
    """
    env = []
    for key, var in _REPO_ENV:
        value = str(repos.get(key) or "").strip()
        if value:
            env.append(f'Environment="{var}={value}"')
    if not env:
        return None
    return (
        "# GENERATED FILE -- do not edit. Regenerate via the fleet config's\n"
        "# repos: section (phrame-fleet-config repository).\n"
        "[Service]\n" + "\n".join(env) + "\n"
    )


def build_user_data(
    hostname: str,
    ssh_keys: list[str],
    drive_key: str,
    minisign_pub: str | None = None,
    repos_dropin: str | None = None,
) -> str:
    """The cloud-init user-data document as a YAML string."""
    doc: dict = {
        "hostname": hostname,
        "prefer_fqdn": False,
        "ssh_authorized_keys": ssh_keys,
        "ssh_pwauth": False,
        "write_files": [
            {
                # The frame has no keyboard: the owner's admin account needs
                # passwordless sudo (or serial console). 0440 root:root or sudo
                # ignores the file.
                "path": SUDOERS_PATH,
                "owner": "root:root",
                "permissions": "0440",
                "content": "pi ALL=(ALL) NOPASSWD:ALL\n",
            },
            {
                # Owned by the unprivileged service user prepare_rootfs.sh creates;
                # the engine config references it by this exact path.
                "path": DRIVE_KEY_PATH,
                "owner": "phrame:phrame",
                "permissions": "0600",
                "content": drive_key,
            },
        ],
    }
    if minisign_pub:
        # The pinned release trust anchor (fleet.yml signing.minisign_pub):
        # verify.sh prefers this file over the public key shipped in the code
        # repository, so the key that carries trust is provisioned outside the
        # channel it verifies. A PUBLIC key -- safe to read, hard to misuse.
        doc["write_files"].append(
            {
                "path": MINISIGN_PUB_PATH,
                "owner": "root:root",
                "permissions": "0644",
                "content": minisign_pub,
            }
        )
    if repos_dropin:
        # One identical drop-in per pulling unit (update + bootstrap); the
        # drop-in directories survive later releases, so the pin sticks.
        for unit in REPOS_DROPIN_UNITS:
            doc["write_files"].append(
                {
                    "path": f"/etc/systemd/system/{unit}.d/{REPOS_DROPIN_NAME}",
                    "owner": "root:root",
                    "permissions": "0644",
                    "content": repos_dropin,
                }
            )
    body = yaml.dump(doc, Dumper=_Dumper, sort_keys=False, width=10**6)
    header = (
        "#cloud-config\n"
        "# GENERATED FILE -- do not edit. Regenerate with:\n"
        "#   deploy/image/prepare_boot.py " + hostname + "\n"
        "# Sources: the phrame-fleet-config repository (fleet.yml +\n"
        f"# devices/{hostname}.yml + secrets/*.age).\n"
    )
    return header + body


def build_network_config(ssid: str, psk: str) -> str:
    """The cloud-init network-config document (Wi-Fi), as a YAML string."""
    doc: dict = {
        "version": 2,
        "renderer": "NetworkManager",
        "wifis": {
            "wlan0": {
                "dhcp4": True,
                # A frame with no matching network must still boot: the
                # provisioning access point takes over when Wi-Fi is absent.
                "optional": True,
                "access-points": {ssid: {"password": psk}},
            }
        },
    }
    header = (
        "# GENERATED FILE -- do not edit. Regenerate with:\n"
        "#   deploy/image/prepare_boot.py\n"
        "# Source: the phrame-fleet-config repository (devices/<hostname>.yml\n"
        "# wifi.ssid + secrets/wifi-<ssid>.psk.age).\n"
    )
    return header + yaml.dump(doc, Dumper=_Dumper, sort_keys=False, width=10**6)


# --- the managed config.txt block ------------------------------------------------


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursive dict merge: ``override`` wins per leaf key."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def merge_boot(fleet: dict, device: dict) -> dict:
    """Fleet-wide ``boot:`` with the device's own layered on top, per key."""
    return _deep_merge(fleet.get("boot") or {}, device.get("boot") or {})


def build_config_lines(boot: dict) -> list[str]:
    """The config.txt lines the merged ``boot:`` section asks for.

    Fixed emission order: the firmware dtparams first, then the display
    timing, then any raw ``config_lines:`` escape hatch. A key set to false
    (or left out) emits nothing.
    """
    lines: list[str] = []
    if boot.get("watchdog"):
        # the firmware watchdog overlay creates /dev/watchdog that systemd's
        # RuntimeWatchdogSec (set by prepare_rootfs.sh) points at
        lines.append("dtparam=watchdog=on")
    if boot.get("i2c"):
        # the TPhat button board is a capacitive controller on the ARM I2C bus
        lines.append("dtparam=i2c_arm=on")
    display = boot.get("display") or {}
    for key, template in _DISPLAY_LINES:
        value = display.get(key)
        if value not in (None, ""):
            lines.append(template.format(value=str(value).strip()))
    for line in boot.get("config_lines") or []:
        if str(line).strip():
            lines.append(str(line).strip())
    return lines


def write_config_txt(boot_dir: Path, lines: list[str]) -> str:
    """Manage the generated block inside ``<boot_dir>/config.txt``.

    config.txt is an ini-style file: the general section is everything before
    the first ``[section]`` header (``[all]``, ``[pi4]``, ``[cm5]`` ...), and
    each header opens a section that applies only to the listed models. The
    generated block therefore goes into the general section -- right before
    the first section header -- never at the end of the file, where it would
    silently belong to whatever section the file happened to end with.

    Everything between the markers is replaced with ``lines``; everything
    else is the image's own config and stays untouched -- including a block
    left at the end of the file by an older run, which is removed from there.
    Idempotent: the file is rewritten only when the block would change.
    Returns a short description of what happened (for the log).
    """
    target = boot_dir / "config.txt"
    existing = target.read_text() if target.is_file() else ""
    kept: list[str] = []
    inside = False
    for line in existing.splitlines():
        if line.strip() == CONFIG_BEGIN:
            inside = True
        elif inside:
            if line.strip() == CONFIG_END:
                inside = False
        else:
            kept.append(line)
    while kept and not kept[0].strip():
        kept.pop(0)
    while kept and not kept[-1].strip():
        kept.pop()

    # The general section ends right before the first section header; with no
    # header at all the whole file is general, and the block goes at the end.
    insert_at = len(kept)
    for index, line in enumerate(kept):
        if _SECTION_HEADER.match(line):
            insert_at = index
            break

    head, tail = kept[:insert_at], kept[insert_at:]
    # normalise the blank lines around the split so re-runs converge
    while head and not head[-1].strip():
        head.pop()
    while tail and not tail[0].strip():
        tail.pop(0)
    parts: list[str] = []
    if head:
        parts += head + [""]
    parts += [CONFIG_BEGIN, *lines, CONFIG_END]
    if tail:
        parts += [""] + tail
    new = "\n".join(parts) + "\n"
    if new == existing:
        return "config.txt block already up to date"
    target.write_text(new)
    return f"managed {len(lines)} line(s) of config.txt in {target}"


# --- main -------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("hostname", help="the frame's hostname (its device file name)")
    parser.add_argument(
        "--fleet-dir",
        type=Path,
        default=FLEET_DIR,
        help="fleet-config checkout (default: the deploy/fleet directory)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path.cwd(),
        help="where to write user-data / network-config (default: the cwd; "
        "point it at the mounted boot partition to write there directly)",
    )
    args = parser.parse_args()

    fleet_file = args.fleet_dir / "fleet.yml"
    device_file = args.fleet_dir / "devices" / f"{args.hostname}.yml"
    if not device_file.is_file():
        die(f"no device file {device_file}; add the frame to the fleet config first")
    fleet: dict = yaml.safe_load(fleet_file.read_text()) if fleet_file.is_file() else {}
    device: dict = yaml.safe_load(device_file.read_text()) or {}
    if device.get("hostname") != args.hostname:
        die(
            f"{device_file.name} declares hostname "
            f"{device.get('hostname')!r}, expected {args.hostname!r}"
        )

    # The release trust anchor is a PUBLIC key from fleet.yml (signing.
    # minisign_pub); optional -- without it the frame falls back to the public
    # key shipped in the code repository (verify.sh), which is the upstream
    # default but is not a real anchor for anyone who can push.
    signing = fleet.get("signing") or {}
    minisign_pub = str(signing.get("minisign_pub") or "").strip() or None
    if not minisign_pub:
        log(
            "no signing.minisign_pub in fleet.yml; releases will be verified "
            "against the key shipped in the code repository (upstream default)"
        )

    # The boot hardware settings (firmware watchdog overlay, the I2C bus and
    # the panel/display timing) live in the fleet config too: manage the
    # generated block in the boot partition's config.txt. Opt-in -- without a
    # boot: section anywhere the image's config.txt is left alone.
    boot = merge_boot(fleet, device)
    if boot:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        log(write_config_txt(args.out_dir, build_config_lines(boot)))
    else:
        log("no boot: section in the fleet config; leaving config.txt alone")

    # Optional repo pinning (fleet.yml / device yml repos:): a systemd drop-in
    # so the updater and the bootstrap pull the fleet's own repos (or a held-
    # back tag) instead of the upstream defaults. Omitted entirely when unset.
    repos_dropin = build_repos_dropin(merge_repos(fleet, device))
    if repos_dropin:
        log("repos: section present; writing the systemd repo pin drop-in")

    identity, identity_is_temp = resolve_identity()
    try:
        # The Drive key is what every frame needs; it is a hard requirement.
        drive_key = decrypt_blob(identity, args.fleet_dir / "secrets" / "drive_key.json.age")

        out_files: dict[str, str] = {
            "user-data": build_user_data(
                args.hostname,
                merge_ssh_keys(fleet, device),
                drive_key,
                minisign_pub,
                repos_dropin,
            )
        }

        # Wi-Fi is optional: only when the device file names a network AND its
        # passphrase blob exists. Without both, first-boot provisioning (the
        # setup access point) is the intended path for this frame.
        wifi = device.get("wifi") or {}
        ssid = wifi.get("ssid")
        if ssid:
            psk_blob = args.fleet_dir / "secrets" / f"wifi-{ssid}.psk.age"
            if not psk_blob.is_file():
                log(f"no {psk_blob.name}; skipping network-config (provisioning will set up Wi-Fi)")
            else:
                psk = decrypt_blob(identity, psk_blob).strip()
                out_files["network-config"] = build_network_config(ssid, psk)

        args.out_dir.mkdir(parents=True, exist_ok=True)
        for name, content in out_files.items():
            target = args.out_dir / name
            target.write_text(content)
            target.chmod(0o644)
            log(f"wrote {target}")
    finally:
        if identity_is_temp and identity is not None:
            identity.unlink(missing_ok=True)
    return 0


# Multi-line strings (the Drive key JSON) as YAML literal blocks; everything
# else stays plain. Registered on a dedicated Dumper so nothing else changes.
class _Dumper(yaml.SafeDumper):
    pass


def _str_presenter(dumper: _Dumper, data: str) -> yaml.ScalarNode:
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_Dumper.add_representer(str, _str_presenter)


if __name__ == "__main__":
    sys.exit(main())
