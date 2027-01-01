#!/usr/bin/env bash
#
# prepare_rootfs.sh -- thin wrapper around the Ansible OS channel (ADR 0023).
#
# The rootfs configuration itself lives in deploy/ansible/site.yml (tags: os);
# this script keeps the image-path CLI and elevates itself, then runs the
# playbook against the mounted root partition of the image:
#
#   full  -> --tags os      provision (packages, locale, timezone, user,
#                           bootstrap/provisioning install) + tweaks + boot
#                           + trim + hostname
#   --tail -> --tags tail   tweaks/boot/trim only (hostname/sysctl/SD-budget,
#                           panel-console + I2C heal, unit trim), no apt
#   --live -> --tags tail   the same, against the running frame (root=/)
#
# The boot-partition files are the sibling's job: prepare_boot.sh writes the
# fleet-config-driven user-data / network-config and manages the generated
# config.txt block. prepare.sh runs both halves with one command.
#
# usage: prepare_rootfs.sh <mounted-image-root> [hostname]   full provision + trim
#        prepare_rootfs.sh --tail <mounted-image-root> [hostname]  trim only, no provision
#        prepare_rootfs.sh --live [hostname]               trim only, on the running frame
set -euo pipefail

# Everything below this line needs root (apt, install, symlinks, sysctl).
# Run it as yourself -- prepare.sh and standalone invocations both work -- and
# the script elevates right here, so the caller's session (and its keyring,
# which the boot half needs) is never wrapped in sudo.
if [[ "${EUID}" -ne 0 && -z "${_PHRAME_ROOTFS_ELEVATED:-}" ]]; then
    export _PHRAME_ROOTFS_ELEVATED=1
    exec sudo -- "$0" "$@"
fi

TAIL_ONLY=0
while :; do
    case "${1:-}" in
        --live)
            TAIL_ONLY=1
            shift
            IMAGE_ROOT="/"
            ;;
        --tail)
            TAIL_ONLY=1
            shift
            IMAGE_ROOT="${1:?usage: prepare_rootfs.sh --tail <mounted-image-root> [hostname]}"
            shift
            ;;
        *)
            break
            ;;
    esac
done
if [[ -z "${IMAGE_ROOT:-}" ]]; then
    IMAGE_ROOT="${1:?usage: prepare_rootfs.sh <mounted-image-root> [hostname] | --tail <root> [hostname] | --live [hostname]}"
    shift
fi
DEVICE_HOSTNAME="${1:-}"

if [[ "${IMAGE_ROOT}" != "/" ]]; then
    [[ -f "${IMAGE_ROOT}/etc/os-release" ]] || {
        echo "prepare_rootfs.sh: ${IMAGE_ROOT} is not a root filesystem" >&2
        exit 1
    }
fi

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ANSIBLE_DIR="${REPO_ROOT}/deploy/ansible"

command -v ansible-playbook >/dev/null 2>&1 || {
    echo "prepare_rootfs.sh: ansible-playbook not found (apt install ansible-core)" >&2
    exit 1
}

# Belt: the playbook tears its chroot bind-mounts down in post_tasks, but a
# failed run must not leave the build host's mounts behind either.
if [[ "${IMAGE_ROOT}" != "/" ]]; then
    # shellcheck disable=SC2154
    trap 'for m in sys proc dev/pts dev; do umount "${IMAGE_ROOT}/${m}" 2>/dev/null || true; done' EXIT
fi

PLAYBOOK_ARGS=(
    -i "${ANSIBLE_DIR}/inventory/localhost.ini"
    "${ANSIBLE_DIR}/site.yml"
)
if ((TAIL_ONLY)); then
    # --tail/--live: the trim/hostname/sysctl/SD-budget steps only -- no apt,
    # no provisioning. On a live frame these were applied at flash time; on an
    # image they were applied by a previous full run. Idempotent either way.
    PLAYBOOK_ARGS+=(--tags tail)
else
    PLAYBOOK_ARGS+=(--tags os)
fi
if [[ "${IMAGE_ROOT}" != "/" ]]; then
    PLAYBOOK_ARGS+=(-e "phrame_image_build=true" -e "phrame_root=${IMAGE_ROOT}")
fi
if [[ -n "${DEVICE_HOSTNAME}" ]]; then
    PLAYBOOK_ARGS+=(-e "phrame_hostname=${DEVICE_HOSTNAME}")
fi

echo "==> ansible-playbook (os channel): ${PLAYBOOK_ARGS[*]}"
ansible-playbook "${PLAYBOOK_ARGS[@]}"

echo "==> done (root filesystem); boot-partition files: run prepare_boot.sh or prepare.sh"