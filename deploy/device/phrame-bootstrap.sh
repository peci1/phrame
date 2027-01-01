#!/usr/bin/env bash
#
# phrame-bootstrap.sh -- first-boot application install (the image layer).
#
# A flashed frame has the OS but no application (the venv cannot be built in
# an offline chroot). This unit runs once, after provisioning has brought the
# network up: it pulls the pinned signed revision of the config repo, verifies
# it, builds the engine from that exact revision and installs it with the
# playbook's release role (ADR 0023) -- the same path as an update, so a fresh
# frame and an updated frame converge on one code path. On success it disables
# itself; on failure it stays enabled and retries on the next boot.
#
# An existing installation is never touched: if /opt/phrame/current exists
# (with or without a release marker) the application is already installed and
# phrame-update.service keeps it current.
#
# Environment:
#   PHRAME_CONFIG_REPO      config repo to pull from (default: this fleet's,
#                           public repo over anonymous HTTPS -- both repos
#                           are public, no deploy key exists on the frame)
#   PHRAME_CONFIG_VERSION   tag to pin to, or `latest` (default: latest)
#   PHRAME_FLEET_REPO       fleet-config repo (default: public, anonymous
#                           HTTPS)
#   PHRAME_FLEET_VERSION    fleet-config tag to pin to, or `latest` (default)
#   PHRAME_BOOT_WAIT        seconds to wait for the repo to become reachable
#                           before giving up on this boot (default: 1200)
set -euo pipefail

REPO="${PHRAME_CONFIG_REPO:-https://github.com/peci1/phrame.git}"
VERSION="${PHRAME_CONFIG_VERSION:-latest}"
FLEET_REPO="${PHRAME_FLEET_REPO:-https://github.com/peci1/phrame-fleet-config.git}"
FLEET_VERSION="${PHRAME_FLEET_VERSION:-latest}"
BOOT_WAIT="${PHRAME_BOOT_WAIT:-1200}"

# Never prompt for credentials (a headless frame has no terminal).
export GIT_TERMINAL_PROMPT=0

APP_DIR=/opt/phrame
CURRENT="${APP_DIR}/current"
STATE=/var/lib/phrame/updater
REPO_DIR="${STATE}/repo"
# The fleet-config checkout: its own repository, kept separate from the app
# checkout (the two release channels move independently).
FLEET_REPO_DIR="${STATE}/fleet"
# The build log goes to a tmpfs, never to the SD card (ADR 0018): it is verbose
# and only needed to diagnose a failed build during this run; /run is volatile.
LOG_DIR=/run/phrame-bootstrap

log() { echo "phrame-bootstrap: $*"; }

# --- fleet configuration (a second, independently signed release channel) ------
# Same channel as phrame-update.sh: pull the fleet-config repo's newest signed
# v* tag, verify it with the code repo's verify.sh (trusted key pinned at
# /etc/phrame/minisign.pub) and apply it. Best-effort: a fleet-config problem
# must not leave the frame without an application.
apply_fleet_config() {
    local target="${FLEET_VERSION}"
    if [[ "${target}" == "latest" ]]; then
        target="$(git ls-remote --tags --refs "${FLEET_REPO}" 'refs/tags/v*' 2>/dev/null \
            | sed 's|.*refs/tags/||' | sort -V | tail -1)" || true
    fi
    [[ -n "${target}" ]] || { log "no v* tag in ${FLEET_REPO}"; return 1; }
    if [[ ! -d "${FLEET_REPO_DIR}/.git" ]]; then
        git clone --quiet "${FLEET_REPO}" "${FLEET_REPO_DIR}"
    fi
    # Point the checkout at the configured URL (self-heal for checkouts
    # carrying the old SSH origin).
    git -C "${FLEET_REPO_DIR}" remote set-url origin "${FLEET_REPO}"
    git -C "${FLEET_REPO_DIR}" fetch --quiet --tags origin
    git -C "${FLEET_REPO_DIR}" checkout --quiet --force "refs/tags/${target}"
    git -C "${FLEET_REPO_DIR}" clean --quiet -fdx
    "${REPO_DIR}/deploy/signing/verify.sh" "${FLEET_REPO_DIR}" "${target}" || return 1
    # the fleet role runs the applier (hostname + sources) from the verified
    # app checkout against the verified fleet checkout
    run_playbook --tags fleet \
        -e "phrame_repo_root=${REPO_DIR}" \
        -e "phrame_fleet_dir=${FLEET_REPO_DIR}"
}

# One invocation path for the playbook runs (see phrame-update.sh): the
# inventory and site.yml come from the verified checkout.
run_playbook() {
    ansible-playbook \
        -i "${REPO_DIR}/deploy/ansible/inventory/localhost.ini" \
        "${REPO_DIR}/deploy/ansible/site.yml" "$@"
}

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
# Point the checkout at the configured URL (self-heal for checkouts
# carrying the old SSH origin).
git remote set-url origin "${REPO}"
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
# sync first: a checkout cloned before the submodule URL moved to HTTPS still
# carries the old URL in its .git/config.
git submodule sync --quiet vendor/epiframe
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
run_playbook --tags release \
    -e "phrame_repo_root=${REPO_DIR}" \
    -e "phrame_engine_tarball=${REPO_DIR}/deploy/device/dist/epiframe-src.tar.gz" \
    -e "phrame_release_rev=${VERSION}"

# Fleet configuration (hostname, centrally managed sources) is its own
# signed channel, verified and applied like the application above. Best-effort:
# a fleet-config problem must not leave the frame without an application.
if command -v python3 >/dev/null && python3 -c 'import yaml' 2>/dev/null; then
    apply_fleet_config ||
        log "WARNING: fleet configuration not applied (application still installed)"
else
    log "WARNING: python3/PyYAML unavailable; skipping fleet configuration"
fi

log "${VERSION} installed; the application is live"
systemctl disable phrame-bootstrap.service >/dev/null 2>&1 || true
