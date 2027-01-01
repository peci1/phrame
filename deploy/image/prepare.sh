#!/usr/bin/env bash
#
# Prepare a phrame image (or a running frame) -- the one command per frame.
#
# Orchestrates the two halves, each of which stays single-purpose:
#
#   prepare_rootfs.sh  the root filesystem: chroot provisioning (user,
#                      packages, locale, watchdog), the SD-card write budget,
#                      the boot trim and the hostname -- needs root and
#                      elevates itself with sudo when not run as root;
#   prepare_boot.sh    the boot partition: user-data / network-config / the
#                      managed config.txt block, generated from the fleet
#                      config -- resolves the age identity in the caller's
#                      session (system keyring), so it runs as yourself.
#
# The full path (offline image preparation) runs rootfs first, then boot.
# --tail and --live are rootfs-only by nature: a trim of an existing image or
# of a running frame has no boot generation to do (and no fleet checkout to
# read), so they never invoke the boot half.
#
# Run this as yourself -- no sudo needed. The scripts elevate internally only
# where root is actually required, which keeps the caller's session (and its
# keyring) alive for the boot half. Headless or CI builds without a keyring
# can still pass the identity explicitly: PHRAME_AGE_KEY=... prepare.sh ...
#
# usage: prepare.sh <mounted-image-root> <hostname>     rootfs + boot (full)
#        prepare.sh --tail <mounted-image-root> [hostname]   rootfs only
#        prepare.sh --live [hostname]                      rootfs only, live frame
#        prepare.sh --rootfs-only <mounted-image-root> <hostname>   rootfs half only
#        prepare.sh --boot-only <mounted-image-root> <hostname>     boot half only
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"

MODE="full"
while :; do
    case "${1:-}" in
        --tail)
            MODE="tail"
            shift
            ;;
        --live)
            MODE="live"
            shift
            ;;
        --rootfs-only)
            MODE="rootfs"
            shift
            ;;
        --boot-only)
            MODE="boot"
            shift
            ;;
        *)
            break
            ;;
    esac
done
# --live runs against the running frame: no image root, just an optional
# hostname. Every other mode takes the mounted root first.
if [[ "${MODE}" == "live" ]]; then
    IMAGE_ROOT="/"
    DEVICE_HOSTNAME="${1:-}"
else
    IMAGE_ROOT="${1:-}"
    shift || true
    DEVICE_HOSTNAME="${1:-}"
fi

run_rootfs() {
    local args=()
    case "${MODE}" in
        tail) args+=(--tail "${IMAGE_ROOT}") ;;
        live) args+=(--live) ;;
        *)    args+=("${IMAGE_ROOT}") ;;
    esac
    [[ -n "${DEVICE_HOSTNAME}" ]] && args+=("${DEVICE_HOSTNAME}")
    # no sudo here: the rootfs half elevates itself when it needs root
    "${HERE}/prepare_rootfs.sh" "${args[@]}"
}

run_boot() {
    # The boot half generates from the fleet checkout with the same hostname;
    # FLEET_DIR overrides the checkout location when it is not the default
    # sibling deploy/fleet.
    local args=("${IMAGE_ROOT}" "${DEVICE_HOSTNAME}")
    [[ -n "${FLEET_DIR:-}" ]] && args+=(--fleet-dir "${FLEET_DIR}")
    "${HERE}/prepare_boot.sh" "${args[@]}"
}

if [[ -z "${IMAGE_ROOT}" ]]; then
    echo "usage: prepare.sh <mounted-image-root> <hostname> | --tail <root> [hostname] | --live [hostname] | --rootfs-only|--boot-only <root> <hostname>" >&2
    exit 2
fi
# The boot half builds from the fleet config, which is keyed by hostname.
if [[ "${MODE}" == "boot" || "${MODE}" == "full" ]]; then
    [[ -n "${DEVICE_HOSTNAME}" ]] || {
        echo "prepare.sh: boot generation needs a hostname" >&2
        exit 2
    }
fi

case "${MODE}" in
    tail|live|rootfs)
        # rootfs-only by nature; never touch the boot partition
        run_rootfs
        ;;
    boot)
        run_boot
        ;;
    full)
        run_rootfs
        run_boot
        ;;
esac