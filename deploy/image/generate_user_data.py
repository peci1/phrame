#!/usr/bin/env python3
"""Generate the first-boot cloud-init files for one frame from the fleet config.

The boot partition's ``user-data`` (and optionally ``network-config``) are
**generated**, never hand-edited: everything they carry -- hostname, the
owner's SSH keys, the Drive service-account key and the pinned
release-verification public key -- comes from the fleet-config repository
(phrame-fleet-config, checked out gitignored at ``deploy/fleet/``):

* ``fleet.yml``             -- fleet-wide defaults, including the owner SSH
                               keys and the release trust anchor
                               (``signing.minisign_pub``) baked into every
                               frame;
* ``devices/<hostname>.yml`` -- the frame's file: hostname, extra SSH keys,
                               the Wi-Fi network (optional);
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
the boot partition of the flashed card under exactly those names; see
``docs/build-image.md``.

usage: generate_user_data.py <hostname> [--fleet-dir DIR] [--out-dir DIR]
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - same requirement as the applier
    sys.exit("generate_user_data.py: PyYAML is required (apt install python3-yaml)")

# The fleet-config checkout sits two levels up from deploy/image/ (deploy/fleet/).
FLEET_DIR = Path(__file__).resolve().parents[1] / "fleet"

# Where the generated pieces land on the device (cloud-init write_files).
DRIVE_KEY_PATH = "/var/lib/phrame/drive_key.json"
WIFI_PSK_PATH = "/var/lib/phrame/wifi.psk"
SUDOERS_PATH = "/etc/sudoers.d/010-admin-nopasswd"
# The pinned release trust anchor; deploy/signing/verify.sh prefers this over
# the public key shipped in the code repository (docs/deploy.md).
MINISIGN_PUB_PATH = "/etc/phrame/minisign.pub"

KEYRING_SERVICE = "phrame"
KEYRING_ITEM = "fleet-age-key"


def log(message: str) -> None:
    print(f"generate-user-data: {message}")


def die(message: str) -> None:
    print(f"generate-user-data: {message}", file=sys.stderr)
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
    if identity is not None:
        cmd += ["-i", str(identity)]
    try:
        result = subprocess.run(cmd + [str(blob)], capture_output=True, text=True)
    except FileNotFoundError:
        die("the age CLI is not installed (apt install age); it is needed to decrypt secrets/")
    if result.returncode != 0:
        die(
            f"could not decrypt {blob.name}: {result.stderr.strip() or 'age failed'}\n"
            "  is the fleet age identity correct (PHRAME_AGE_KEY / keyring)?"
        )
    return result.stdout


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


def build_user_data(
    hostname: str, ssh_keys: list[str], drive_key: str, minisign_pub: str | None = None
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
                # Owned by the unprivileged service user customise.sh creates;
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
    body = yaml.dump(doc, Dumper=_Dumper, sort_keys=False, width=10**6)
    header = (
        "#cloud-config\n"
        "# GENERATED FILE -- do not edit. Regenerate with:\n"
        "#   deploy/image/generate_user_data.py " + hostname + "\n"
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
        "#   deploy/image/generate_user_data.py\n"
        "# Source: the phrame-fleet-config repository (devices/<hostname>.yml\n"
        "# wifi.ssid + secrets/wifi-<ssid>.psk.age).\n"
    )
    return header + yaml.dump(doc, Dumper=_Dumper, sort_keys=False, width=10**6)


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

    identity, identity_is_temp = resolve_identity()
    try:
        # The Drive key is what every frame needs; it is a hard requirement.
        drive_key = decrypt_blob(identity, args.fleet_dir / "secrets" / "drive_key.json.age")

        out_files: dict[str, str] = {
            "user-data": build_user_data(
                args.hostname, merge_ssh_keys(fleet, device), drive_key, minisign_pub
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
                # Also drop the passphrase where the fleet applier looks for it
                # (wifi.psk_file), so updates can re-ensure the connection.
                out_files["wifi-psk"] = psk + "\n"

        args.out_dir.mkdir(parents=True, exist_ok=True)
        for name, content in out_files.items():
            target = args.out_dir / name
            target.write_text(content)
            target.chmod(0o644 if name != "wifi-psk" else 0o600)
            log(f"wrote {target}")
        if "wifi-psk" in out_files:
            log(
                "note: 'wifi-psk' is NOT a boot-partition file; copy it to the card "
                f"as {WIFI_PSK_PATH} (0600) if the frame's device file sets wifi.psk_file"
            )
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
