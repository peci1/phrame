#!/usr/bin/env python3
"""Build the signed release manifest (``deploy/signing/make-manifest.py``).

Writes ``MANIFEST.json`` describing what a release contains: the pinned engine
tag, the product version, the config revision and the plugin set. The release
engineer then signs it with the fleet minisign secret key::

    python3 deploy/signing/make-manifest.py --config-version v1.2.3
    minisign -Sm MANIFEST.json   # produces MANIFEST.minisig

The same tool describes a **fleet-config** release (the phrame-fleet-config
repository is its own signed release channel): point ``--repo-dir`` at the
fleet checkout and it writes the minimal manifest that repo carries -- the
engine pin and plugin set are omitted because that repo has neither::

    python3 deploy/signing/make-manifest.py --repo-dir deploy/fleet \\
        --config-version v1.0.0

Frames verify the signature before applying anything (``verify.sh``); a
manifest without a signature is never trusted. The secret key lives only with
the release engineer -- it is never in the repo (ADR 0004).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def engine_pin(root: Path) -> dict[str, str] | None:
    """The engine this release pins: the ``vendor/epiframe`` submodule.

    The commit is the gitlink recorded in this repository's HEAD, so the pin
    is read even when the submodule is not checked out; the branch is the one
    ``.gitmodules`` tracks (the fork's ``phrame`` branch). When HEAD does not
    carry the gitlink yet (the conversion is not committed), the submodule
    checkout's HEAD is the best available pin.
    """
    commit = ""
    try:
        out = subprocess.run(
            ["git", "ls-tree", "HEAD", "vendor/epiframe"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        )
        # "160000 commit <sha>\tvendor/epiframe"
        fields = out.stdout.split()
        if len(fields) >= 3 and fields[1] == "commit":
            commit = fields[2]
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    if not commit and (root / "vendor" / "epiframe").is_dir():
        # The gitlink is not committed yet; the submodule checkout's HEAD is
        # the best available pin. Only code repos have the submodule at all --
        # the fleet-config checkout does not, and gets no engine pin.
        try:
            out = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=root / "vendor" / "epiframe",
                check=True,
                capture_output=True,
                text=True,
            )
            commit = out.stdout.strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            commit = "unknown"
    if not commit:
        return None
    return {"branch": "phrame", "commit": commit}


def git_revision(root: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        )
        return out.stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def plugins(root: Path) -> list[str] | None:
    """The product-layer plugin folders present in the release."""
    plugins_dir = root / "plugins"
    if not plugins_dir.is_dir():
        return None
    return sorted(p.name for p in plugins_dir.iterdir() if (p / "_plugin.py").is_file())


def build_manifest(root: Path, config_version: str) -> dict[str, object]:
    manifest: dict[str, object] = {
        "config_version": config_version,
        "git_revision": git_revision(root),
    }
    pin = engine_pin(root)
    if pin is not None:
        manifest["engine"] = pin
    plugin_list = plugins(root)
    if plugin_list is not None:
        manifest["plugins"] = plugin_list
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config-version",
        required=True,
        help="the release tag/commit this manifest describes",
    )
    parser.add_argument(
        "--repo-dir",
        default=str(REPO_ROOT),
        help="the repository the release describes (default: this code repo; "
        "point it at a fleet-config checkout for a fleet release)",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="where to write the manifest (default: the repo-dir root)",
    )
    args = parser.parse_args()

    repo_dir = Path(args.repo_dir).resolve()
    out_path = Path(args.output) if args.output else repo_dir / "MANIFEST.json"
    manifest = build_manifest(repo_dir, args.config_version)
    out_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {out_path}")
    print(json.dumps(manifest, indent=2, sort_keys=True))
    print("\nnow sign it:  minisign -Sm <manifest>   (fleet secret key)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
