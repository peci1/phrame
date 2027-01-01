#!/usr/bin/env bash
#
# Prepare the boot partition's files for one frame.
#
# Thin wrapper around prepare_boot.py, which does the work (it is the tested
# piece -- the YAML, the age decryption, the managed config.txt block). What
# bash owns here is the boot-directory default: the boot partition is
# <image-root>/boot/firmware (its mount point on the device, see
# partitions.txt), or PHRAME_BOOT_DIR when it is mounted separately.
#
# Runs as yourself, never under sudo: the decryption identity comes from
# PHRAME_AGE_KEY or the system keyring, and the keyring lookup only works in
# the caller's session. Generation therefore happens in a staging directory
# (on tmpfs by default) and only the final copy into the boot partition is
# elevated -- with sudo, and only when the partition is not user-writable.
# The staging directory holds the plaintext drive key, so it is wiped on
# exit; on a normal desktop /tmp is tmpfs and it never touches disk.
#
# usage: prepare_boot.sh <mounted-image-root> <hostname> [--fleet-dir DIR]
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
IMAGE_ROOT="${1:?usage: prepare_boot.sh <mounted-image-root> <hostname> [--fleet-dir DIR]}"
shift
DEVICE_HOSTNAME="${1:?usage: prepare_boot.sh <mounted-image-root> <hostname> [--fleet-dir DIR]}"
shift
BOOT_DIR="${PHRAME_BOOT_DIR:-${IMAGE_ROOT}/boot/firmware}"

STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE}"' EXIT

# config.txt is edited in place: seed the staging copy with the stock file so
# the generated block merges into the real one. No stock config.txt means the
# boot partition is not mounted at BOOT_DIR (a real Raspberry Pi OS boot
# partition always ships one) -- refuse rather than fabricate a config.txt
# that would contain only the generated block.
if [[ ! -f "${BOOT_DIR}/config.txt" ]]; then
    echo "prepare_boot.sh: no config.txt in ${BOOT_DIR}" >&2
    echo "the boot partition is probably not mounted there; mount it at" >&2
    echo "${IMAGE_ROOT}/boot/firmware (docs/build-image.md step 2) or point" >&2
    echo "PHRAME_BOOT_DIR at the mounted boot partition" >&2
    exit 1
fi
cp "${BOOT_DIR}/config.txt" "${STAGE}/config.txt"

python3 "${HERE}/prepare_boot.py" "${DEVICE_HOSTNAME}" --out-dir "${STAGE}" "$@"

# Copy the generated files into the boot partition. Mode and timestamps are
# preserved, ownership is not: the partition is usually vfat, where chown does
# not work. Elevate only when the caller cannot write there.
if [[ -w "${BOOT_DIR}" ]]; then
    cp -R --preserve=mode,timestamps "${STAGE}/." "${BOOT_DIR}/"
else
    sudo cp -R --preserve=mode,timestamps "${STAGE}/." "${BOOT_DIR}/"
fi