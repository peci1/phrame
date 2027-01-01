#!/usr/bin/env bash
#
# phrame-update.sh -- the application update channel of a frame (ADR 0004).
#
# The frames are off most of the time and have no keyboard, so updates are
# pulled: this script (run by phrame-update.service on a jittered timer) fetches
# the pinned signed revision of the config repo (this repository), verifies its
# signature with deploy/signing/verify.sh, builds the engine from that exact
# revision (deploy/build-engine.sh packs the engine submodule at the commit
# this release pins), installs it into the inactive A/B slot (the playbook's
# release role -> /opt/phrame/releases/<rev>), switches the /opt/phrame/current
# symlink and restarts the service. The update commits only if the frame passes
# a health gate (engine up, API answering, display alive) within a window;
# otherwise the previous symlink is restored, the failed release is recorded
# and never retried, so a bad release cannot brick a frame (FR-13).
#
# A *failed install* (the playbook aborts mid-run) is handled the same way:
# the previous slot is restored and the failed release is left for the next
# cycle (transient causes -- pip network, full disk -- deserve a retry), so an
# update can never leave the frame's boot chain pointing at a half-built slot
# (the failure mode that stranded the bench frame in rescue mode).
#
# The engine's own updater is NOT used: it tracks upstream ePiframe releases,
# which would replace the phrame fork. check_new_version=0 keeps the upstream
# offer out of the WebUI.
#
# The fleet configuration is a *second*, independently signed release channel:
# the fleet-config repo (phrame-fleet-config) carries its own signed v* tags,
# pulled, verified with the same signing infrastructure and applied on every
# run -- so a config-only change reaches the frames without a new app tag.
#
# Since ADR 0023 the playbook is the system-state manager: the OS itself is
# converged once per release (--tags os, best-effort, marker-guarded below),
# the application install and the rollback convergence run through the release
# role (--tags release), and the fleet apply through the fleet role (--tags
# fleet) -- all from the verified checkout. ansible-core is a hard image
# dependency for this reason.
#
# Environment:
#   PHRAME_CONFIG_REPO      config repo to pull from (default: this fleet's,
#                           public repo over anonymous HTTPS -- both repos
#                           are public, no deploy key exists on the frame)
#   PHRAME_CONFIG_VERSION   tag to pin to, or `latest` for the newest signed
#                           v* tag (default: latest)
#   PHRAME_FLEET_REPO       fleet-config repo (default: public, anonymous
#                           HTTPS)
#   PHRAME_FLEET_VERSION    fleet-config tag to pin to, or `latest` (default)
#   PHRAME_HEALTH_WINDOW    seconds the health gate waits (default: 300)
#
# usage: phrame-update.sh [--dry-run]
set -euo pipefail

REPO="${PHRAME_CONFIG_REPO:-https://github.com/peci1/phrame.git}"
VERSION="${PHRAME_CONFIG_VERSION:-latest}"
FLEET_REPO="${PHRAME_FLEET_REPO:-https://github.com/peci1/phrame-fleet-config.git}"
FLEET_VERSION="${PHRAME_FLEET_VERSION:-latest}"
HEALTH_WINDOW="${PHRAME_HEALTH_WINDOW:-300}"
DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

# Never prompt for credentials (a headless frame has no terminal).
export GIT_TERMINAL_PROMPT=0

APP_DIR=/opt/phrame
CURRENT="${APP_DIR}/current"
STATE=/var/lib/phrame/updater
REPO_DIR="${STATE}/repo"
# The fleet-config checkout: its own repository, kept separate from the app
# checkout (the two release channels move independently).
FLEET_REPO_DIR="${STATE}/fleet"
FAILED="${STATE}/failed"
# The release whose OS state the last successful convergence applied. Tags are
# immutable, so a frame already converged on the target release skips the
# playbook instead of re-applying idempotent no-ops on the slow SD every
# cycle; a failed convergence writes no marker and retries next cycle. Remove
# the file to force a re-convergence.
OS_CONVERGED_MARKER="${STATE}/os-converged"
# The updater runs as root while the state directory belongs to the service
# user, and git refuses to touch a repository whose owner differs ("detected
# dubious ownership") -- which failed every update on a frame whose repo was
# created by an earlier run. Trust it for this process only, through git's
# environment configuration: it leaves no global config behind and works no
# matter which user the unit runs as.
export GIT_CONFIG_COUNT=2
export GIT_CONFIG_KEY_0=safe.directory
export GIT_CONFIG_VALUE_0="${REPO_DIR}"
export GIT_CONFIG_KEY_1=safe.directory
export GIT_CONFIG_VALUE_1="${FLEET_REPO_DIR}"
# Update logs go to a tmpfs, never to the SD card (ADR 0018): the build and
# install output is verbose and belongs in RAM for the duration of the run, so
# a failed update can still be diagnosed with `tail`. /run is volatile, which
# is fine for these logs; the progress lines above go to the journal anyway.
LOG_DIR=/run/phrame-updater
MARKER=PHRAME_RELEASE          # file inside a release: version + commit
# Marker file shown on the display while an update is actively in progress
# (not during the initial "checking" phase, only when actual work begins).
# The power daemon also checks this to avoid powering off mid-update.
UPDATE_MARKER=/run/phrame/update-in-progress

log() { echo "phrame-update: $*"; }
fail() { log "FAIL: $*"; exit 1; }

# Create the update marker to indicate active work (shown on display, 
# blocks poweroff until cleared)
mark_update_start() {
    mkdir -p "$(dirname "$UPDATE_MARKER")"
    echo "started=$(date -Iseconds)" >"$UPDATE_MARKER"
    log "update in progress, marking display"
}

# The marker is removed on every exit path -- success, failure or signal -- so
# the display never stays stuck on the update image and power-off is never
# blocked forever. An inline command rather than a named function: shellcheck's
# reachability analysis does not count a function referenced only by a trap as
# used (SC2317), and the cleanup is one `rm`.
trap 'rm -f "$UPDATE_MARKER"' EXIT

# --- fleet configuration (a second, independently signed release channel) ------
# The fleet-config repo (phrame-fleet-config) carries its own signed v* tags.
# Pulling, verifying and applying it is independent of the application release:
# a config-only change (a new Drive folder, a new frame, a renamed hostname)
# reaches the frames on the next timer tick without a new app tag.
#
# The tools come from the *verified app checkout* (this script runs
# ${REPO_DIR}/deploy/signing/verify.sh and ${REPO_DIR}/deploy/
# apply_fleet_config.py), and the trusted key is the one pinned on the device
# (/etc/phrame/minisign.pub) -- the config channel reuses the code repo's
# signing infrastructure end to end. Best-effort: a fleet-config problem is
# logged, never fails the run.
update_fleet_config() {
    local target="${FLEET_VERSION}"
    if [[ "${target}" == "latest" ]]; then
        target="$(git ls-remote --tags --refs "${FLEET_REPO}" 'refs/tags/v*' \
            | sed 's|.*refs/tags/||' | sort -V | tail -1)"
    fi
    [[ -n "${target}" ]] || { log "no v* tag in ${FLEET_REPO}; fleet config not applied"; return 1; }
    if [[ ! -d "${FLEET_REPO_DIR}/.git" ]]; then
        git clone --quiet "${FLEET_REPO}" "${FLEET_REPO_DIR}"
    fi
    # Point the checkout at the configured URL: frames imaged with the old
    # SSH default carry an SSH origin and would keep failing to fetch after
    # the transport moved to anonymous HTTPS.
    git -C "${FLEET_REPO_DIR}" remote set-url origin "${FLEET_REPO}"
    git -C "${FLEET_REPO_DIR}" fetch --quiet --tags origin
    # Same rule as the app checkout: it exists to be applied from, nothing
    # else -- discard leftover changes and untracked files.
    git -C "${FLEET_REPO_DIR}" checkout --quiet --force "refs/tags/${target}"
    git -C "${FLEET_REPO_DIR}" clean --quiet -fdx
    "${REPO_DIR}/deploy/signing/verify.sh" "${FLEET_REPO_DIR}" "${target}" || return 1
    if ((DRY_RUN)); then
        log "dry run: would apply fleet config ${target}"
        return 0
    fi
    # the fleet role runs the applier (hostname + sources) from the verified
    # app checkout against the verified fleet checkout
    run_playbook --tags fleet \
        -e "phrame_repo_root=${REPO_DIR}" \
        -e "phrame_fleet_dir=${FLEET_REPO_DIR}"
}

# --- the playbook (ADR 0023) ---------------------------------------------------
# One invocation path for every playbook run: the inventory and site.yml come
# from the verified checkout, the extra arguments select the tag group and the
# run's variables. --dry-run maps onto ansible's --check.
run_playbook() {
    local args=(-i "${REPO_DIR}/deploy/ansible/inventory/localhost.ini"
        "${REPO_DIR}/deploy/ansible/site.yml")
    if ((DRY_RUN)); then args+=(--check); fi
    ansible-playbook "${args[@]}" "$@"
}

# OS convergence, best-effort: the frame applies the OS state the verified
# release declares (packages, locale, SD budget, trim, watchdog, updates
# config) even when the application is already current. A failure is logged,
# never fails the run -- the app channel must not depend on it.
#
# Once per release, not once per cycle: a convergence run is minutes of
# small tasks on a Zero W, and a steady-state cycle (the common case -- the
# app is already current) would pay it every six hours for a playbook that
# changes nothing. The marker records the release already applied; the next
# tag re-converges, a failed run leaves the marker for a retry, and removing
# the marker forces one (an operator experiment, a drift to repair).
converge_os() {
    if ! command -v ansible-playbook >/dev/null 2>&1; then
        log "WARNING: ansible-playbook unavailable; OS not converged"
        return 1
    fi
    if [[ -f "${OS_CONVERGED_MARKER}" ]] &&
            [[ "$(head -1 "${OS_CONVERGED_MARKER}")" == "${VERSION}" ]]; then
        log "OS already converged for ${VERSION}; skipping"
        return 0
    fi
    run_playbook --tags os \
        -e "phrame_repo_root=${REPO_DIR}" \
        >>"${LOG_DIR}/os.log" 2>&1 || {
        tail -20 "${LOG_DIR}/os.log" || true
        return 1
    }
    # A --check run proves nothing about the real state; only a real run
    # records the marker.
    if ((DRY_RUN)); then
        log "dry run: would record the OS convergence for ${VERSION}"
        return 0
    fi
    echo "${VERSION}" >"${OS_CONVERGED_MARKER}"
}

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
# Point the checkout at the configured URL (self-heal for frames whose
# checkout still carries the old SSH origin).
git remote set-url origin "${REPO}"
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

# OS convergence, once per release (marker-guarded), best-effort (ADR 0023):
# the frame applies the OS state this verified release declares -- packages,
# locale, SD budget, trim, watchdog, updates config -- whether or not the
# application changes. A failure is logged, never fails the run.
converge_os ||
    log "WARNING: OS convergence failed; the run continues"

# The fleet-config channel runs on *every* cycle -- including the
# already-current, forward-only-refused and rollback paths below -- because it
# is independent of the application release. Applied before the build so a
# config-only change lands without touching the app at all.
if command -v python3 >/dev/null && python3 -c 'import yaml' 2>/dev/null; then
    update_fleet_config ||
        log "WARNING: fleet configuration not applied; the run continues"
else
    log "WARNING: python3/PyYAML unavailable; skipping fleet configuration"
fi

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

# Actual work begins now - mark for display and poweroff blocking
mark_update_start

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
# sync first: a frame cloned before the submodule URL moved to HTTPS still
# carries the old URL in its .git/config.
git submodule sync --quiet vendor/epiframe
git submodule update --init vendor/epiframe ||
    fail "engine submodule sync failed"
log "building the engine from ${VERSION} (submodule at the pinned commit)"
bash deploy/build-engine.sh >"${STATE}/build.log" 2>&1 ||
    fail "engine build failed (see ${STATE}/build.log)"

PREV="$(readlink -f "${CURRENT}" 2>/dev/null || true)"
log "installing into a new release slot"
run_playbook --tags release \
    -e "phrame_repo_root=${REPO_DIR}" \
    -e "phrame_engine_tarball=${REPO_DIR}/deploy/device/dist/epiframe-src.tar.gz" \
    -e "phrame_release_rev=${VERSION}" \
    >>"${STATE}/install.log" 2>&1 || {
    tail -20 "${STATE}/install.log" || true
    # A failed install must never leave the frame unbootable. The release
    # role flips `current` only after the slot is fully staged (end of
    # services.yml), so `current` normally still points at the previous slot
    # -- this restores it explicitly for the cases where it does not (a
    # failure after the flip, or a release role from an older tag whose flip
    # ran mid-install). A `current` pointing at an incomplete slot breaks
    # the whole default-target chain and the next boot falls into rescue
    # mode. The failed release is NOT blacklisted: an install can fail for
    # transient reasons (pip network, full disk) and the next cycle retries
    # against a frame that is still healthy on the old slot.
    if [[ -n "${PREV}" && -f "${PREV}/units/phrame-engine.service" ]]; then
        if [[ "${PREV}" != "$(readlink -f "${CURRENT}" 2>/dev/null || true)" ]]; then
            ln -sfn "${PREV}" "${CURRENT}"
            log "install failed; the symlink is restored to ${PREV}"
        fi
        # systemd may have re-read the (new) units mid-run; reload so the
        # old release is the one loaded, and bring the services back up on it.
        systemctl daemon-reload
        systemctl restart phrame-engine.service phrame-preconvert.service || true
        systemctl restart phrame-input.service phrame-power.service phrame-webui.service || true
        if [[ "$(sed -n 's/^fim_display=//p' /var/lib/phrame/config/config.cfg \
                2>/dev/null | head -1)" == "1" ]]; then
            # While the update-display watcher holds the panel (its transient
            # unit runs fim on the update image), restarting the resident
            # service would put a second fim on screen -- skip it; the
            # watcher's restore starts the service with the restored slot's
            # script when the marker clears.
            if ! systemctl is-active --quiet phrame-update-fim.service; then
                systemctl restart phrame-fim.service || true
            fi
            # the update-display watcher is release code too, and it is the
            # one that shows (and later clears) the update screen
            systemctl restart phrame-update-display.service || true
        fi
    else
        # No complete previous slot (fresh install, or a pre-migration slot
        # holding the engine only): there is nothing to boot into. Point the
        # default target at multi-user.target so the next boot at least comes
        # up with the OS running (maintenance mode) instead of a dangling
        # target chain -- an operator decides what to do from there.
        ln -sfn /lib/systemd/system/multi-user.target \
            /etc/systemd/system/default.target
        log "install failed with no complete previous slot; default target set" \
            "to multi-user.target (the next boot is a maintenance boot)"
    fi
    fail "release install failed (see ${STATE}/install.log)"
}

WEB_PORT="$(sed -n 's/^web_port=//p' /var/lib/phrame/config/config.cfg 2>/dev/null | head -1)"
WEB_PORT="${WEB_PORT:-8080}"
FIM_DISPLAY="$(sed -n 's/^fim_display=//p' /var/lib/phrame/config/config.cfg 2>/dev/null | head -1)"

log "restarting the application services"
# The daemons run the release's code too (their packages live under the A/B
# slot), so they restart with it -- otherwise they would keep the previous
# release's code until the next reboot. The release role already reloaded
# systemd; the units themselves may have changed with the release.
systemctl restart phrame-engine.service phrame-preconvert.service
systemctl restart phrame-input.service phrame-power.service phrame-webui.service || true
if [[ "${FIM_DISPLAY}" == "1" ]]; then
    # The update-display watcher takes fim over for the duration of the run
    # (its transient unit owns the panel); restarting the resident service
    # now would put a second fim on screen. The watcher's restore starts the
    # service with the new slot's script when the marker clears.
    if ! systemctl is-active --quiet phrame-update-fim.service; then
        systemctl restart phrame-fim.service || true
    fi
    systemctl restart phrame-update-display.service || true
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
    # (Fleet configuration is a separate channel and was already applied above,
    # independently of this application release.)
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
        # Rollback convergence (ADR 0023): re-checkout A's tag and re-run the
        # playbook against A's slot, so the frame lands in the state A's own
        # signed release defines -- the symlinks, units, sudoers and OS config
        # that B's run may have touched -- instead of merely "the old symlink".
        # A's playbook runs from A's checkout; convergence is additive to the
        # already-flipped state, so the worst case equals today's rollback.
        if command -v ansible-playbook >/dev/null 2>&1; then
            A_REV="$(sed -n 's/^version=//p' "${PREV}/${MARKER}" 2>/dev/null | head -1)"
            if [[ -n "${A_REV}" ]] &&
                    git rev-parse --quiet --verify "refs/tags/${A_REV}" >/dev/null; then
                git checkout --quiet --force "refs/tags/${A_REV}"
                git clean --quiet -fdx
                run_playbook --tags release,os \
                    -e "phrame_repo_root=${REPO_DIR}" \
                    -e "phrame_release_dir=${PREV}" \
                    -e phrame_converge_only=true \
                    >>"${LOG_DIR}/converge.log" 2>&1 ||
                    log "WARNING: rollback convergence failed (see ${LOG_DIR}/converge.log); staying on A"
            fi
        fi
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
