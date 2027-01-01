#!/usr/bin/env bash
#
# Verify a checked-out release before the frame applies it (ADR 0023,
# superseding ADR 0004's channel split).
#
# phrame-update.sh (and phrame-bootstrap.sh on first boot) call this after
# checking out a signed tag and before installing or running the playbook. It
# verifies the signed release manifest (MANIFEST.json) against
# its minisign signature using the fleet public key. A missing key, manifest or
# signature -- or a mismatch -- exits non-zero, so an unverified or tampered
# config is never applied; the timer simply retries later.
#
# usage: verify.sh <repo-dir> <version>
set -euo pipefail

REPO_DIR="${1:?usage: verify.sh <repo-dir> <version>}"
VERSION="${2:?usage: verify.sh <repo-dir> <version>}"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Trust anchor resolution order:
#   1. $PHRAME_MINISIGN_PUB (operator override / third-party pinning),
#   2. the key pinned at imaging time (/etc/phrame/minisign.pub, written by
#      deploy/image/prepare_boot.py from fleet.yml's signing.minisign_pub),
#   3. the copy shipped in this repository.
# The in-repo key is only the upstream default: it lives in the very repo being
# verified, so anyone who can push could swap it -- the pinned key is the one
# that carries trust. A missing key fails closed either way (nothing applied).
PUB_KEY="${PHRAME_MINISIGN_PUB:-}"
if [[ -z "${PUB_KEY}" && -f /etc/phrame/minisign.pub ]]; then
    PUB_KEY=/etc/phrame/minisign.pub
fi
if [[ -z "${PUB_KEY}" ]]; then
    echo "verify.sh: warning: no pinned key at /etc/phrame/minisign.pub; using the repo copy (upstream default)" >&2
    PUB_KEY="${HERE}/minisign.pub"
fi
MANIFEST="${REPO_DIR}/MANIFEST.json"
SIGNATURE="${REPO_DIR}/MANIFEST.minisig"

fail() {
    echo "verify.sh: $*" >&2
    exit 1
}

command -v minisign >/dev/null 2>&1 || fail "minisign is not installed"
[[ -f "${PUB_KEY}" ]] || fail "missing public key ${PUB_KEY} (provision the fleet key; see README.md)"
[[ -f "${MANIFEST}" ]] || fail "missing manifest ${MANIFEST}"
[[ -f "${SIGNATURE}" ]] || fail "missing signature ${SIGNATURE}"

# The manifest must describe the revision we actually checked out -- for a tag
# pin, whose manifest declares exactly that tag. A branch or commit pin carries
# whatever release its tip is at (the product branch `main` tracks the newest
# signed release), so there only the signature is checked; comparing a release
# name against a ref name would always fail.
if command -v python3 >/dev/null 2>&1 && [[ "${VERSION}" == v* ]]; then
    declared="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get('config_version',''))" "${MANIFEST}" 2>/dev/null || true)"
    if [[ -n "${declared}" && "${declared}" != "${VERSION}" ]]; then
        fail "manifest config_version '${declared}' != requested '${VERSION}'"
    fi
fi

# -P takes a bare base64 string; $(cat) would include the untrusted-comment
# line and fail to decode, so pass the key file with -p instead.
minisign -Vm "${MANIFEST}" -p "${PUB_KEY}" -x "${SIGNATURE}" >/dev/null ||
    fail "manifest signature verification failed"

echo "verify.sh: ${VERSION} verified against the fleet key"