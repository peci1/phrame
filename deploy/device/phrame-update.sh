#!/usr/bin/env bash
#
# phrame-update.sh -- the application update channel of a frame (ADR 0004).
#
# The frames are off most of the time and have no keyboard, so updates are
# pulled: this script (run by phrame-update.service on a jittered timer) fetches
# the pinned signed revision of the config repo (this repository), verifies its
# signature with deploy/signing/verify.sh, builds the engine from that exact
# revision (deploy/build-engine.sh packs the engine submodule at the commit
# this release pins), installs it into the inactive A/B slot (deploy/device/
# setup.sh -> /opt/phrame/releases/<rev>), switches the /opt/phrame/current
# symlink and restarts the service. The update commits only if the frame passes
# a health gate (engine up, API answering, display alive) within a window;
# otherwise the previous symlink is restored, the failed release is recorded
# and never retried, so a bad release cannot brick a frame (FR-13).
#
# The engine's own updater is NOT used: it tracks upstream ePiframe releases,
# which would replace the phrame fork. check_new_version=0 keeps the upstream
# offer out of the WebUI.
#
# Environment:
#   PHRAME_CONFIG_REPO      config repo to pull from (default: this fleet's,
#                           over SSH -- the repo is private)
#   PHRAME_CONFIG_VERSION   tag to pin to, or `latest` for the newest signed
#                           v* tag (default: latest)
#   PHRAME_DEPLOY_KEY       read-only SSH deploy key for the private repo
#                           (default: /etc/phrame/deploy_key)
#   PHRAME_HEALTH_WINDOW    seconds the health gate waits (default: 300)
#
# usage: phrame-update.sh [--dry-run]
set -euo pipefail

REPO="${PHRAME_CONFIG_REPO:-git@github.com:peci1/phrame.git}"
VERSION="${PHRAME_CONFIG_VERSION:-latest}"
HEALTH_WINDOW="${PHRAME_HEALTH_WINDOW:-300}"
# Read-only SSH deploy key for the private config repo (the frame cannot pull
# anonymously). Placed on the device at imaging time, never committed; see
# docs/deploy.md "Granting a frame read access".
DEPLOY_KEY="${PHRAME_DEPLOY_KEY:-/etc/phrame/deploy_key}"
DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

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
FAILED="${STATE}/failed"
# The updater runs as root while the state directory belongs to the service
# user, and git refuses to touch a repository whose owner differs ("detected
# dubious ownership") -- which failed every update on a frame whose repo was
# created by an earlier run. Trust it for this process only, through git's
# environment configuration: it leaves no global config behind and works no
# matter which user the unit runs as.
export GIT_CONFIG_COUNT=1
export GIT_CONFIG_KEY_0=safe.directory
export GIT_CONFIG_VALUE_0="${REPO_DIR}"
# Update logs go to a tmpfs, never to the SD card (ADR 0018): the build and
# install output is verbose and belongs in RAM for the duration of the run, so
# a failed update can still be diagnosed with `tail`. /run is volatile, which
# is fine for these logs; the progress lines above go to the journal anyway.
LOG_DIR=/run/phrame-updater
MARKER=PHRAME_RELEASE          # file inside a release: version + commit

log() { echo "phrame-update: $*"; }
fail() { log "FAIL: $*"; exit 1; }

[[ $(id -u) -eq 0 ]] || fail "must run as root (the update moves /opt/phrame)"
mkdir -p "${STATE}" "${LOG_DIR}"

# --- resolve the target version ------------------------------------------------
# `latest` is the newest v* tag in the repo (version-sorted, so v1.10.0 >
# v1.9.0). Tags are immutable once pushed, so `latest` is deterministic.
if [[ "${VERSION}" == "latest" ]]; then
    VERSION="$(git ls-remote --tags --refs "${REPO}" 'refs/tags/v*' \
        | sed 's|.*refs/tags/||' | sort -V | tail -1)"
fi
[[ -n "${VERSION}" ]] || fail "no v* tag found in ${REPO}"
log "target release: ${VERSION} (from ${REPO})"

# A release that failed the health gate once is never retried automatically;
# it takes an operator to clear ${FAILED} (the version is recorded there).
if [[ -f "${FAILED}" ]] && grep -qxF "${VERSION}" "${FAILED}"; then
    log "${VERSION} previously failed the health gate; skipping (see ${FAILED})"
    exit 0
fi

# --- fetch + verify -------------------------------------------------------------
if [[ ! -d "${REPO_DIR}/.git" ]]; then
    # A full clone (not shallow): the health-gate ancestor check below needs
    # the history between releases. The repo is small.
    git clone --quiet "${REPO}" "${REPO_DIR}"
fi
cd "${REPO_DIR}"
git fetch --quiet --tags origin
# This checkout exists to be built from, nothing else -- nobody edits it, and a
# leftover change there (an operator's experiment, an interrupted build) must
# not be able to block every later update with "your local changes would be
# overwritten". Discard it, and any file the previous build left untracked.
git checkout --quiet --force "refs/tags/${VERSION}"
git clean --quiet -fdx
TARGET_COMMIT="$(git rev-parse HEAD)"

./deploy/signing/verify.sh "${REPO_DIR}" "${VERSION}" ||
    fail "signature verification failed for ${VERSION}; not applying anything"

# --- what is installed? ---------------------------------------------------------
INSTALLED_REV=""
INSTALLED_COMMIT=""
if [[ -f "${CURRENT}/${MARKER}" ]]; then
    INSTALLED_REV="$(sed -n 's/^version=//p' "${CURRENT}/${MARKER}" | head -1)"
    INSTALLED_COMMIT="$(sed -n 's/^commit=//p' "${CURRENT}/${MARKER}" | head -1)"
fi

if [[ "${INSTALLED_REV}" == "${VERSION}" ]]; then
    log "already on ${VERSION}; nothing to do"
    exit 0
fi

if ((DRY_RUN)); then
    log "dry run: would move ${INSTALLED_REV:-<none>} -> ${VERSION} (${TARGET_COMMIT})"
    exit 0
fi

# Forward-only: a release may only move the symlink to a descendant of the
# installed commit, so a stale or replayed tag can never downgrade a frame.
# A frame whose installed release has no known commit (built by hand, before
# the marker carried a revision, or recorded as the literal `unknown`) is
# allowed once; the marker is written by the install below.
if [[ -n "${INSTALLED_COMMIT}" && "${INSTALLED_COMMIT}" != "unknown" ]] &&
        ! git merge-base --is-ancestor "${INSTALLED_COMMIT}" "${TARGET_COMMIT}"; then
    log "refusing to move ${INSTALLED_REV} (${INSTALLED_COMMIT}) -> ${VERSION}" \
        "(${TARGET_COMMIT}): not a descendant of the installed release"
    exit 0
fi

# --- build + install -------------------------------------------------------------
# The engine is the `vendor/epiframe` submodule (the fork's `phrame` branch,
# public): sync its working tree to the commit this release pins. A plain
# checkout of the config repo leaves the submodule at whatever commit the
# previous run left it at.
log "syncing the engine submodule"
git submodule update --init vendor/epiframe ||
    fail "engine submodule sync failed"
log "building the engine from ${VERSION} (submodule at the pinned commit)"
bash deploy/build-engine.sh >"${STATE}/build.log" 2>&1 ||
    fail "engine build failed (see ${STATE}/build.log)"

PREV="$(readlink -f "${CURRENT}" 2>/dev/null || true)"
log "installing into a new release slot"
bash deploy/device/setup.sh \
    --engine-tarball deploy/device/dist/epiframe-src.tar.gz \
    --rev "${VERSION}" >>"${STATE}/install.log" 2>&1 || {
    tail -20 "${STATE}/install.log" || true
    fail "setup.sh failed (see ${STATE}/install.log)"
}

WEB_PORT="$(sed -n 's/^web_port=//p' /var/lib/phrame/config/config.cfg 2>/dev/null | head -1)"
WEB_PORT="${WEB_PORT:-8080}"
FIM_DISPLAY="$(sed -n 's/^fim_display=//p' /var/lib/phrame/config/config.cfg 2>/dev/null | head -1)"

log "restarting the application services"
# The daemons run the release's code too (their packages live under the A/B
# slot), so they restart with it -- otherwise they would keep the previous
# release's code until the next reboot. setup.sh already reloaded systemd;
# the units themselves may have changed with the release.
systemctl restart phrame-engine.service phrame-preconvert.service
systemctl restart phrame-input.service phrame-power.service phrame-webui.service || true
if [[ "${FIM_DISPLAY}" == "1" ]]; then
    systemctl restart phrame-fim.service || true
fi

# --- health gate -----------------------------------------------------------------
# The update commits only if the frame comes up healthy within the window;
# otherwise the previous symlink goes back and this release is blacklisted.
log "health gate: waiting up to ${HEALTH_WINDOW}s for the frame to come up"
deadline=$(( $(date +%s) + HEALTH_WINDOW ))
healthy=0
while (( $(date +%s) < deadline )); do
    if systemctl is-active --quiet phrame-engine.service &&
            curl -fsS -o /dev/null --max-time 5 \
                "http://127.0.0.1:${WEB_PORT}/api/get_status" &&
            { [[ "${FIM_DISPLAY}" != "1" ]] || pgrep -x fim >/dev/null; }; then
        healthy=1
        break
    fi
    sleep 5
done

if ((healthy)); then
    log "${VERSION} installed and healthy; update committed"
    # Fleet configuration (hostname, Wi-Fi, centrally managed sources) rides the
    # same verified checkout. Applied AFTER the app committed, so a fleet-config
    # problem can never roll back a good application update; a failure here is
    # logged but does not fail the update.
    if command -v python3 >/dev/null && python3 -c 'import yaml' 2>/dev/null; then
        python3 deploy/fleet/apply_fleet_config.py ||
            log "WARNING: fleet configuration apply failed (app update still committed)"
    else
        log "WARNING: python3/PyYAML unavailable; skipping fleet configuration"
    fi
    exit 0
fi

log "health gate failed for ${VERSION}; rolling back"
echo "${VERSION}" >>"${FAILED}"
ROLLED_BACK=0
if [[ -n "${PREV}" && -d "${PREV}" && "${PREV}" != "$(readlink -f "${CURRENT}")" ]]; then
    if [[ -f "${PREV}/units/phrame-engine.service" ]]; then
        ln -sfn "${PREV}" "${CURRENT}"
        ROLLED_BACK=1
        log "symlink restored to ${PREV}"
        # the units belong to the release too (they live in its slot), so
        # systemd must re-read them before the old release runs again
        systemctl daemon-reload
    else
        # A pre-migration slot holds the engine only -- its units, helpers and
        # sudoers were copied beside the slot, not into it. Flipping to such a
        # slot would leave the stable unit symlinks dangling: a frame whose
        # units cannot be loaded is worse than one running the failed release,
        # so the frame stays put and an operator decides.
        log "WARNING: ${PREV} predates the full-release A/B layout; staying on" \
            "${VERSION} (blacklisted) rather than leaving dangling units"
    fi
fi
systemctl restart phrame-engine.service phrame-preconvert.service || true
systemctl restart phrame-input.service phrame-power.service phrame-webui.service || true
if ((ROLLED_BACK)); then
    fail "${VERSION} did not pass the health gate; rolled back and blacklisted"
fi
fail "${VERSION} did not pass the health gate; blacklisted (no rollback target)"
