#!/usr/bin/env bash
#
# sign-release.sh -- sign a release file with the fleet minisign secret key.
#
# The secret key never lives as a loose file on the build host: it is stored in
# the system keyring (Secret Service -- GNOME Keyring, KWallet) and looked up
# with secret-tool, mirroring the age identity used at image generation time
# (deploy/image/generate_user_data.py). minisign reads the secret key from a
# real file and the passphrase from stdin, so the key is written to a
# tmpfs-backed temporary directory for the duration of the run only -- it
# never lands on persistent disk, in the repo, or in shell history.
#
# Key material, in order of preference:
#   PHRAME_MINISIGN_SEC    path to the minisign secret key file (headless/CI)
#   PHRAME_MINISIGN_PASS   its passphrase (headless/CI; omit for unencrypted
#                          keys or when the keyring holds it)
#   keyring:  secret-tool lookup service phrame item fleet-minisign-sec
#             secret-tool lookup service phrame item fleet-minisign-pass
#
# usage: sign-release.sh [-x <sigfile>] <file>
#
#   <file>  the release file to sign (MANIFEST.json in practice)
#   -x      where to write the signature (default: <file> without a trailing
#           ".json", plus ".minisig" -- MANIFEST.json becomes MANIFEST.minisig,
#           the name verify.sh reads)

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

SIGFILE=""
if [[ "${1:-}" == "-x" ]]; then
    SIGFILE="${2:?sign-release.sh: -x needs a signature file path}"
    shift 2
fi
[[ $# -eq 1 ]] || { echo "usage: $0 [-x <sigfile>] <file>" >&2; exit 2; }
FILE="$1"
[[ -f "${FILE}" ]] || { echo "sign-release.sh: no such file: ${FILE}" >&2; exit 2; }
SIGFILE="${SIGFILE:-${FILE%.json}.minisig}"

command -v minisign >/dev/null 2>&1 || {
    echo "sign-release.sh: minisign is not installed" >&2
    exit 1
}

KEYRING_SERVICE=phrame
keyring_lookup() { secret-tool lookup service "${KEYRING_SERVICE}" item "$1"; }

# --- the secret key: env file override, else the keyring -----------------------
if [[ -n "${PHRAME_MINISIGN_SEC:-}" ]]; then
    KEY_FILE="${PHRAME_MINISIGN_SEC}"
    [[ -f "${KEY_FILE}" ]] || {
        echo "sign-release.sh: PHRAME_MINISIGN_SEC points at a missing file: ${KEY_FILE}" >&2
        exit 1
    }
else
    command -v secret-tool >/dev/null 2>&1 || {
        echo "sign-release.sh: secret-tool is unavailable; set PHRAME_MINISIGN_SEC to the key file" >&2
        exit 1
    }
    # Prefer a real tmpfs so the plaintext key never touches persistent storage.
    tmpbase=/tmp
    [[ -d /dev/shm && -w /dev/shm ]] && tmpbase=/dev/shm
    tmpdir="$(mktemp -d "${tmpbase}/phrame-sign.XXXXXXXX")"
    # shellcheck disable=SC2064  # expand tmpdir now, on purpose
    trap "rm -rf '${tmpdir}'" EXIT
    chmod 700 "${tmpdir}"
    KEY_FILE="${tmpdir}/key.sec"
    keyring_lookup fleet-minisign-sec > "${KEY_FILE}" 2>/dev/null || {
        echo "sign-release.sh: no keyring entry 'service ${KEYRING_SERVICE} item fleet-minisign-sec'" >&2
        echo "  store it once: secret-tool store --label='phrame fleet minisign secret key' \\" >&2
        echo "      service ${KEYRING_SERVICE} item fleet-minisign-sec < phrame-fleet.sec" >&2
        exit 1
    }
    [[ -s "${KEY_FILE}" ]] || {
        echo "sign-release.sh: the keyring returned an empty secret key" >&2
        exit 1
    }
    chmod 600 "${KEY_FILE}"
fi

# --- the passphrase: env override, else the keyring -----------------------------
# Unencrypted keys ignore the passphrase entirely; minisign reads it from stdin.
PASS=""
if [[ -n "${PHRAME_MINISIGN_PASS:-}" ]]; then
    PASS="${PHRAME_MINISIGN_PASS}"
elif command -v secret-tool >/dev/null 2>&1; then
    PASS="$(keyring_lookup fleet-minisign-pass 2>/dev/null || true)"
fi

printf '%s\n' "${PASS}" | minisign -Sm "${FILE}" -s "${KEY_FILE}" -x "${SIGFILE}"

# --- sanity check: verify against the fleet public key --------------------------
# Same key frames verify with (in-repo copy = the upstream default; the frame's
# operative anchor is the one pinned at /etc/phrame/minisign.pub at imaging).
PUB_KEY="${PHRAME_MINISIGN_PUB:-${HERE}/minisign.pub}"
minisign -Vm "${FILE}" -p "${PUB_KEY}" -x "${SIGFILE}" >/dev/null || {
    echo "sign-release.sh: FAIL -- the signature does not verify against ${PUB_KEY}" >&2
    exit 1
}
echo "sign-release.sh: signed ${FILE} -> ${SIGFILE} (verified against ${PUB_KEY})"