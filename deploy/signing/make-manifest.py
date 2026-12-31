#!/usr/bin/env python3
"""Build the signed release manifest (``deploy/signing/make-manifest.py``).

Writes ``MANIFEST.json`` describing what a release contains: the pinned engine
tag, the product version, the config revision and the plugin set. The release
engineer then signs it with the fleet minisign secret key::

    python3 deploy/signing/make-manifest.py --config-version v1.2.3
    minisign -Sm MANIFEST.json   # produces MANIFEST.minisig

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


def engine_pin() -> dict[str, str]:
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
            cwd=REPO_ROOT,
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
    if not commit:
        try:
            out = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=REPO_ROOT / "vendor" / "epiframe",
                check=True,
                capture_output=True,
                text=True,
            )
            commit = out.stdout.strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            commit = "unknown"
    return {"branch": "phrame", "commit": commit}


def git_revision() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        return out.stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def plugins() -> list[str]:
    """The product-layer plugin folders present in the release."""
    plugins_dir = REPO_ROOT / "plugins"
    if not plugins_dir.is_dir():
        return []
    return sorted(p.name for p in plugins_dir.iterdir() if (p / "_plugin.py").is_file())


def build_manifest(config_version: str) -> dict[str, object]:
    pin = engine_pin()
    return {
        "config_version": config_version,
        "git_revision": git_revision(),
        "engine": pin,
        "plugins": plugins(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config-version",
        required=True,
        help="the release tag/commit this manifest describes",
    )
    parser.add_argument(
        "--output",
        default=str(REPO_ROOT / "MANIFEST.json"),
        help="where to write the manifest (default: repo root)",
    )
    args = parser.parse_args()

    manifest = build_manifest(args.config_version)
    out_path = Path(args.output)
    out_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {out_path}")
    print(json.dumps(manifest, indent=2, sort_keys=True))
    print("\nnow sign it:  minisign -Sm <manifest>   (fleet secret key)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
