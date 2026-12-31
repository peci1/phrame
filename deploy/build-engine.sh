#!/bin/bash
# Build the ePiframe engine source tree for the frame.
#
# The engine lives in the `vendor/epiframe` submodule: the maintainer's fork
# of ePiframe, branch `phrame` -- upstream `v2.5.0` plus the product's changes
# as commits (the former patches/epiframe series, imported 2026-12-31; the
# reasoning is ADR 0020). The build packs the submodule tree as a tarball;
# nothing is generated or patched at build time any more.
#
# The engine deploys as this tree and goes onto the venv's sys.path via a
# .pth file (deploy/device/setup.sh): config/paths.py resolves EPIFRAME_DIR —
# the WebUI templates/ and static/ — as the parent of src/, i.e. the tree
# root. A plain wheel copy installs under site-packages, where that path
# resolves nowhere near the templates, so the engine cannot run from a wheel.
# Upstream runs from a checkout for the same reason; its DEB package installs
# the whole tree under /opt/epiframe.
#
# deploy/device/setup.sh installs this tarball into /opt/phrame/releases/<rev>
# and points /opt/phrame/current at it (the A/B slot the engine updater swaps).
#
# Output: deploy/device/dist/epiframe-src.tar.gz
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/vendor/epiframe"
OUT="$ROOT/deploy/device/dist"
BUILD="$(mktemp -d)"
trap 'rm -rf "$BUILD"' EXIT

# The engine is the `vendor/epiframe` submodule. Checking out the config repo
# (an update pull, a fresh clone) does not populate a submodule on its own, so
# bring it to the commit this release pins before packing. This keeps the build
# self-contained -- notably for the one transition an old updater cannot do
# itself: a frame on a pre-submodule release checks this tree out and runs this
# script without ever having run `git submodule update --init`. The init only
# fires when the submodule is empty; a checked-out tree (even with local edits)
# is packed as-is, so development work is never clobbered.
if [ ! -f "$SRC/src/epiframe/__init__.py" ]; then
  echo "vendor/epiframe is not checked out; initializing the submodule" >&2
  git -C "$ROOT" submodule update --init vendor/epiframe || {
    echo "engine submodule sync failed" >&2
    exit 1
  }
fi

if [ ! -f "$SRC/src/epiframe/__init__.py" ]; then
  echo "vendor/epiframe is still not checked out." >&2
  echo "Run: git submodule update --init vendor/epiframe" >&2
  exit 1
fi

cp -a "$SRC" "$BUILD/epiframe"
cd "$BUILD/epiframe"
# .git (a gitfile pointing into the config repo's .git/modules) and the
# runtime byproducts never ship
rm -rf .git dist logs photos
find . -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true

mkdir -p "$OUT"
rm -f "$OUT/epiframe-src.tar.gz"
tar czf "$OUT/epiframe-src.tar.gz" -C "$BUILD" epiframe
ls -l "$OUT"