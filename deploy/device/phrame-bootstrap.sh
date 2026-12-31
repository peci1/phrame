#!/usr/bin/env bash
#
# phrame-bootstrap.sh -- first-boot application install (the image layer).
#
# A flashed frame has the OS but no application (the venv cannot be built in
# an offline chroot). This unit runs once, after provisioning has brought the
# network up: it pulls the pinned signed revision of the config repo, verifies
# it, builds the engine from that exact revision and installs it with
# deploy/device/setup.sh -- the same path as an update, so a fresh frame and
# an updated frame converge on one code path. On success it disables itself;
# on failure it stays enabled and retries on the next boot.
#
# An existing installation is never touched: if /opt/phrame/current exists
# (with or without a release marker) the application is already installed and
# phrame-update.service keeps it current.
#
# Environment:
#   PHRAME_CONFIG_REPO      config repo to pull from (default: this fleet's,
#                           over SSH -- the repo is private)
#   PHRAME_CONFIG_VERSION   tag to pin to, or `latest` (default: latest)
#   PHRAME_DEPLOY_KEY       read-only SSH deploy key (default:
#                           /etc/phrame/deploy_key)
#   PHRAME_BOOT_WAIT        seconds to wait for the repo to become reachable
#                           before giving up on this boot (default: 1200)
set -euo pipefail

REPO="${PHRAME_CONFIG_REPO:-git@github.com:peci1/phrame.git}"
VERSION="${PHRAME_CONFIG_VERSION:-latest}"
BOOT_WAIT="${PHRAME_BOOT_WAIT:-1200}"
# Read-only SSH deploy key for the private config repo (placed on the device at
# imaging time, never committed); see docs/deploy.md.
DEPLOY_KEY="${PHRAME_DEPLOY_KEY:-/etc/phrame/deploy_key}"

# Never prompt for credentials (a headless frame has no terminal); use the
# deploy key for SSH URLs when present.
export GIT_TERMINAL_PROMPT=0
if [[ -f "${DEPLOY_KEY}" ]]; then
    export GIT_SSH_COMMAND="ssh -i ${DEPLOY_KEY} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
fi

APP_DIR=/opt/phrame
CURRENT="${APP_DIR}/current"
STATE=/var/lib/phrame/updater
REPO_DIR="${STATE}/repo"
# The build log goes to a tmpfs, never to the SD card (ADR 0018): it is verbose
# and only needed to diagnose a failed build during this run; /run is volatile.
LOG_DIR=/run/phrame-bootstrap

log() { echo "phrame-bootstrap: $*"; }

# --- already installed? --------------------------------------------------------
if [[ -e "${CURRENT}" ]]; then
    log "application already installed at $(readlink -f "${CURRENT}" 2>/dev/null || echo "${CURRENT}"); disabling self"
    systemctl disable phrame-bootstrap.service >/dev/null 2>&1 || true
    exit 0
fi

# --- resolve the target ---------------------------------------------------------
if [[ "${VERSION}" == "latest" ]]; then
    # The repo may not be reachable yet (the network comes up during
    # provisioning); resolve `latest` once the repo answers.
    deadline=$(( $(date +%s) + BOOT_WAIT ))
    while true; do
        VERSION="$(git ls-remote --tags --refs "${REPO}" 'refs/tags/v*' 2>/dev/null \
            | sed 's|.*refs/tags/||' | sort -V | tail -1)" || true
        [[ -n "${VERSION}" ]] && break
        if (( $(date +%s) >= deadline )); then
            log "repo ${REPO} unreachable after ${BOOT_WAIT}s; retrying on the next boot"
            exit 1
        fi
        sleep 30
    done
fi
log "target release: ${VERSION}"

# --- fetch + verify -------------------------------------------------------------
mkdir -p "${STATE}" "${LOG_DIR}"
if [[ ! -d "${REPO_DIR}/.git" ]]; then
    git clone --quiet "${REPO}" "${REPO_DIR}"
fi
cd "${REPO_DIR}"
git fetch --quiet --tags origin
git checkout --quiet "refs/tags/${VERSION}"

./deploy/signing/verify.sh "${REPO_DIR}" "${VERSION}" || {
    log "signature verification failed for ${VERSION}; nothing installed"
    exit 1
}

# --- build + install -------------------------------------------------------------
# The engine is the `vendor/epiframe` submodule (the fork's `phrame` branch,
# public): sync its working tree to the commit this release pins. A plain
# checkout of the config repo leaves the submodule at whatever commit the
# previous run left it at.
log "syncing the engine submodule"
git submodule update --init vendor/epiframe || {
    log "engine submodule sync failed"
    exit 1
}
log "building the engine from ${VERSION} (submodule at the pinned commit)"
bash deploy/build-engine.sh >"${LOG_DIR}/build.log" 2>&1 || {
    log "engine build failed (see ${LOG_DIR}/build.log)"
    exit 1
}

log "installing the application"
bash deploy/device/setup.sh \
    --engine-tarball deploy/device/dist/epiframe-src.tar.gz \
    --rev "${VERSION}"

# Fleet configuration (hostname, Wi-Fi, centrally managed sources) from the same
# verified checkout. Best-effort: a fleet-config problem must not leave the frame
# without an application.
if command -v python3 >/dev/null && python3 -c 'import yaml' 2>/dev/null; then
    python3 deploy/fleet/apply_fleet_config.py ||
        log "WARNING: fleet configuration apply failed (application still installed)"
else
    log "WARNING: python3/PyYAML unavailable; skipping fleet configuration"
fi

log "${VERSION} installed; the application is live"
systemctl disable phrame-bootstrap.service >/dev/null 2>&1 || true
