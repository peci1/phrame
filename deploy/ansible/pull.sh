#!/usr/bin/env bash
# ansible-pull entry point for the phrame fleet.
#
# Run from a systemd timer (ansible-pull-phrame.timer) on the frame; the frame
# is off most of the time, so the timer is `Persistent=true` and a frame that
# missed a run catches up on the next boot. Pull mode (not push) is the only
# option for devices that are mostly powered off and have no keyboard.
#
# The config repo is signature-verified before anything is applied (see
# deploy/signing/verify.sh); a failed verification exits non-zero and the
# timer simply retries later -- a bad config run never bricks a frame.
set -euo pipefail

: "${PHRAME_CONFIG_REPO:?PHRAME_CONFIG_REPO must be set (the signed config repo)}"
: "${PHRAME_CONFIG_VERSION:?PHRAME_CONFIG_VERSION must be set (tag or commit)}"

WORK_DIR="${PHRAME_ANSIBLE_DIR:-/var/lib/phrame/ansible}"
REPO_DIR="${WORK_DIR}/repo"

mkdir -p "${WORK_DIR}"
cd "${WORK_DIR}"

# Fetch the pinned config revision (shallow, deterministic).
if [[ ! -d "${REPO_DIR}/.git" ]]; then
    git clone --quiet "${PHRAME_CONFIG_REPO}" "${REPO_DIR}"
fi
cd "${REPO_DIR}"
git fetch --quiet --depth 1 origin "${PHRAME_CONFIG_VERSION}"
git checkout --quiet FETCH_HEAD

# Verify the checkout signature before applying anything.
"${REPO_DIR}/deploy/signing/verify.sh" "${REPO_DIR}" "${PHRAME_CONFIG_VERSION}"

# Apply to this frame (pull mode => localhost, local connection). The repo
# root is passed so roles can find the unit files / plugins in this checkout.
exec ansible-playbook \
    --connection=local \
    --inventory "${REPO_DIR}/deploy/ansible/inventory/localhost.ini," \
    --limit phrame_frames \
    --extra-vars "phrame_repo_root=${REPO_DIR}" \
    "${REPO_DIR}/deploy/ansible/site.yml" \
    "$@"