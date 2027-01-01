#!/usr/bin/env bash
#
# setup.sh -- install the phrame application on a frame in production form.
#
# Runs ON the device (as root, or via sudo). It is idempotent: a frame that is
# already set up changes nothing. This is the product installer the image
# recipe and the fleet path seed from; the engine updater maintains the app
# slot afterwards (ADR 0004).
#
#   deploy/build-engine.sh   (host)  builds the engine source tarball
#   deploy/device/setup.sh   (device) installs engine + plugins + daemons +
#                                    config + units + sudoers, enables + starts
#
# Layout (matches deploy/ansible/group_vars/phrame_frames.yml):
#   /opt/phrame/releases/<rev>/           one release -- everything this install
#                                         takes from the repo, nothing else:
#     epiframe/                           the engine source tree
#     plugins/                            the phrame_* plugin tree
#     src/                                the input/power daemon packages
#     bin/                                the root helper commands
#     units/                              the systemd unit files
#     sudoers/                            the sudoers.d fragments
#     share/                              the welcome image + status-bar font
#   /opt/phrame/current -> releases/<rev> the active release (the A/B symlink)
#   /opt/phrame/venv                      the Python venv (engine + app deps).
#                                         Deliberately outside the slot: the
#                                         dependencies are pinned per
#                                         requirements.txt, and a rollback keeps
#                                         the new venv -- the old engine runs on
#                                         it (the pins only ever move forward).
#   /var/lib/phrame/config                config.cfg
#   /var/lib/phrame/data                  engine state (index, cache, displays)
#   /var/lib/phrame/cache                 (reserved; the render cache is under
#                                          data/preconvert -- ADR 0016)
#
# Every stable path the units, wrappers and docs name is a symlink through the
# A/B slot, so a rollback (phrame-update.sh flipping `current`) reverts the
# units, helpers, plugins and daemon code together with the engine -- nothing
# the repo ships is left behind on a rolled-back frame:
#   /opt/phrame/plugins        -> ${current}/plugins
#   /opt/phrame/src            -> ${current}/src
#   /usr/local/bin/phrame-*    -> ${current}/bin/*
#   /etc/systemd/system/phrame-* -> ${current}/units/*
#   /etc/sudoers.d/phrame-*    -> ${current}/sudoers/*
#
# The engine runs from its source tree, not a wheel: the WebUI templates/ and
# static/ live at the tree root, outside the Python package (the venv puts
# <tree>/src on sys.path via a .pth, so `current` follows the A/B symlink).
set -euo pipefail
# standard permissions for everything created here (dirs 0755, files 0644);
# a restrictive ambient umask would otherwise make /opt/phrame untraversable
# for anyone but the service user (and the venv unreadable).
umask 022

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ENGINE_TARBALL=""
REV=""
START=1          # enable + start the engine and the watcher
DAEMONS=1        # install + enable the input/power daemons too
FORCE_CONFIG=0   # overwrite an existing config.cfg (default: keep it)

usage() {
    cat >&2 <<EOF
usage: setup.sh --engine-tarball <path> [--rev <label>] [--no-start] [--no-daemons]
                [--force-config]

  --engine-tarball  the epiframe-src.tar.gz built by deploy/build-engine.sh
  --rev             release label for /opt/phrame/releases/<rev> (default: the
                    engine version, suffixed with the repo git sha if present);
                    the update channel passes the config-release tag here
  --no-start        install and enable, but do not start the services
  --no-daemons      skip the input/power daemon units
  --force-config    overwrite an existing config.cfg (default: keep it -- the
                    frame's Drive key, sources and panel settings live there)
EOF
    exit 2
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --engine-tarball) ENGINE_TARBALL="${2:?}"; shift 2 ;;
        --rev)            REV="${2:?}"; shift 2 ;;
        --no-start)       START=0; shift ;;
        --no-daemons)     DAEMONS=0; shift ;;
        --force-config)   FORCE_CONFIG=1; shift ;;
        -h|--help)        usage ;;
        *)                usage ;;
    esac
done
[[ -n "${ENGINE_TARBALL}" ]] || usage
[[ -f "${ENGINE_TARBALL}" ]] || { echo "setup.sh: no such tarball: ${ENGINE_TARBALL}" >&2; exit 1; }
[[ -d "${REPO_ROOT}/deploy/device" ]] || { echo "setup.sh: run from the repo checkout" >&2; exit 1; }

PHRAME_USER="phrame"
PHRAME_GROUP="phrame"
APP_DIR="/opt/phrame"
RELEASES="${APP_DIR}/releases"
CURRENT="${APP_DIR}/current"
VENV="${APP_DIR}/venv"
# The stable paths the units, wrappers and docs name. They are symlinks through
# the A/B slot; the real trees live in the release (see the layout above).
PLUGINS="${APP_DIR}/plugins"
SRC="${APP_DIR}/src"
VAR_LIB="/var/lib/phrame"
CONFIG_DIR="${VAR_LIB}/config"
DATA_DIR="${VAR_LIB}/data"

if [[ "$(id -u)" -ne 0 ]]; then
    echo "setup.sh: must run as root (sudo $0 ...)" >&2
    exit 1
fi

# Runtime packages the frame cannot do without. The image recipe
# (deploy/image/prepare_rootfs.sh) installs all of them; ensure them here too
# so a live frame -- or one customised before a package was added -- converges:
#   fim       the resident display engine (fim_display=1, phrame-fim.service)
#   i2c-tools i2cdetect for board diagnostics (a command, not a Python library)
#   minisign  verifies every signed release (deploy/signing/verify.sh, run by
#             phrame-update.sh / phrame-bootstrap.sh)
#
# Deliberately NOT here: the daemons' Python libraries. Every phrame process --
# engine, input, power, provisioning, web UI -- runs from the production venv
# (/opt/phrame/venv/bin/python), so their dependencies live in
# deploy/device/requirements.txt and arrive with the venv. Installing them from
# apt as well is what made it unclear which copy a daemon actually used; one
# interpreter has one answer. The bootstrap is the only thing that runs without
# the venv, and it runs before one exists by design.
#
# The I2C bus itself (dtparam=i2c_arm=on) is a boot-partition line, set by the
# image recipe (deploy/image/). Best-effort: a frame with no network yet
# simply retries via the update timer.
missing=()
command -v fim >/dev/null 2>&1 || missing+=(fim)
command -v i2cdetect >/dev/null 2>&1 || missing+=(i2c-tools)
command -v minisign >/dev/null 2>&1 || missing+=(minisign)
if ((${#missing[@]})); then
    echo "==> installing ${missing[*]}"
    apt-get update -qq >/dev/null 2>&1 || true
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
        "${missing[@]}" >/dev/null 2>&1 || \
        echo "setup.sh: WARNING could not install ${missing[*]}" >&2
fi

# Default release label: the engine version (+ repo git sha when available).
if [[ -z "${REV}" ]]; then
    REV="$(tar -xzOf "${ENGINE_TARBALL}" epiframe/pyproject.toml 2>/dev/null \
        | sed -n 's/^version *= *"\([^"]*\)".*/\1/p' | head -1)"
    [[ -n "${REV}" ]] || REV="dev"
    SHA="$(git -C "${REPO_ROOT}" rev-parse --short HEAD 2>/dev/null || true)"
    [[ -n "${SHA}" ]] && REV="${REV}+${SHA}"
fi
RELEASE_DIR="${RELEASES}/${REV}"
# The release's payload directories. Everything the repo ships lands in the
# slot; the stable paths (PLUGINS, SRC, /usr/local/bin, /etc/systemd/system,
# /etc/sudoers.d) point at them through the A/B `current` symlink, so a
# rollback reverts all of it together (see the layout comment above).
REL_PLUGINS="${RELEASE_DIR}/plugins"
REL_SRC="${RELEASE_DIR}/src"
REL_BIN="${RELEASE_DIR}/bin"
REL_UNITS="${RELEASE_DIR}/units"
REL_SUDOERS="${RELEASE_DIR}/sudoers"
REL_SHARE="${RELEASE_DIR}/share"

# stage_bin <repo-file> <command-name> <mode>
#   Copies a root helper into the release slot and points its stable path at it
#   through the A/B `current` symlink, so a rollback reverts the helper together
#   with the code it covers. sudo executes these as root, hence root ownership
#   (set once, after every stage, below).
stage_bin() {
    install -m "$3" "$1" "${REL_BIN}/$2"
    ln -sfn "${CURRENT}/bin/$2" "/usr/local/bin/$2"
}

# stage_unit <repo-file> <unit-name>
#   The same for a systemd unit: systemd follows the symlink, `systemctl enable`
#   records the stable path, and a rollback reverts the unit too.
stage_unit() {
    install -m 0644 "$1" "${REL_UNITS}/$2"
    ln -sfn "${CURRENT}/units/$2" "/etc/systemd/system/$2"
}

echo "==> phrame production setup (rev ${REV})"

echo "==> ${PHRAME_USER} user, group and directories"
if ! getent group "${PHRAME_GROUP}" >/dev/null; then
    groupadd --system "${PHRAME_GROUP}"
fi
if ! id "${PHRAME_USER}" >/dev/null 2>&1; then
    useradd --system --home "${VAR_LIB}" --gid "${PHRAME_GROUP}" \
        --shell /usr/sbin/nologin "${PHRAME_USER}"
fi
# fbi needs the console; the touch screen needs the input device; the power
# switch needs GPIO; and the TPhat button board (Cap1166) needs I2C -- on
# Raspberry Pi OS /dev/i2c-* is root:i2c mode 0660, so the service user must be
# in the `i2c` group to open it. (fbi itself runs as root via sudoers; these are
# the service user's own access for the input/power daemons and any direct fb
# use.) Add each group that exists -- a frame may lack one (e.g. no `render`).
for group in video tty render input gpio i2c; do
    if getent group "${group}" >/dev/null; then
        usermod -aG "${group}" "${PHRAME_USER}"
    fi
done
install -d -o "${PHRAME_USER}" -g "${PHRAME_GROUP}" -m 0755 \
    "${RELEASES}" "${VAR_LIB}" "${CONFIG_DIR}" "${DATA_DIR}" \
    "${VAR_LIB}/cache" "${VAR_LIB}/log"

echo "==> Python venv at ${VENV}"
if [[ ! -x "${VENV}/bin/python" ]]; then
    python3 -m venv "${VENV}"
fi
# piwheels: prebuilt armv6 wheels (Pillow, cryptography, ...); the canonical
# host (the old hostedpi mirror never answered). pip reads $VIRTUAL_ENV/pip.conf,
# so this applies to every pip run in this venv.
cat > "${VENV}/pip.conf" <<'PIP'
[global]
extra-index-url = https://www.piwheels.org/simple
PIP
"${VENV}/bin/python" -m pip install --quiet --upgrade pip
echo "==> installing the engine dependencies (piwheels)"
# shellcheck disable=SC2086
"${VENV}/bin/pip" install --quiet -r "${REPO_ROOT}/deploy/device/requirements.txt"

echo "==> extracting the engine to ${RELEASE_DIR}"
if [[ ! -d "${RELEASE_DIR}/epiframe" ]]; then
    install -d "${RELEASE_DIR}"
    tar -xzf "${ENGINE_TARBALL}" -C "${RELEASE_DIR}"
fi
ln -sfn "${RELEASE_DIR}" "${CURRENT}"
# Release marker: the config-release tag this slot was installed as, plus the
# config-repo commit it was built from. phrame-update.sh compares the marker
# against the signed repo tag to decide whether an update is due, and uses the
# commit for its forward-only check (a release may not move the symlink to a
# commit that is not a descendant of the installed one).
{
    echo "version=${REV}"
    echo "commit=$(git -C "${REPO_ROOT}" rev-parse HEAD 2>/dev/null || echo unknown)"
} > "${RELEASE_DIR}/PHRAME_RELEASE"
# The engine runs from the tree: put <tree>/src on sys.path via a .pth. It
# names the stable `current` symlink, so it follows the A/B swap.
SITE="$("${VENV}/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
echo "${CURRENT}/epiframe/src" > "${SITE}/phrame-engine.pth"
# the `epiframe` command for the unit's ExecStart (and for `epiframe status`)
cat > "${VENV}/bin/epiframe" <<'WRAP'
#!/bin/sh
# phrame: run the ePiframe CLI from the active release tree.
exec "$(dirname "$0")/python" -m epiframe "$@"
WRAP
chmod 0755 "${VENV}/bin/epiframe"
chown -R --recursive "${PHRAME_USER}:${PHRAME_GROUP}" "${APP_DIR}"

echo "==> plugins and daemon packages (into the release slot)"
# The installer used to accept being run from inside the tree it installs into
# (an admin copying the repository to /opt/phrame/src and running it from
# there). That flow is gone: the slot's paths are now symlinks through the A/B
# link, and replacing them would delete the checkout the script is running
# from. Run it from any other checkout -- the updater and the bootstrap both
# do.
SLOT_SRC="$(readlink -f "${RELEASE_DIR}/src" 2>/dev/null || printf '%s\n' "${RELEASE_DIR}/src")"
if [[ "$(cd "${REPO_ROOT}" && pwd -P)" == "${SLOT_SRC}" ]]; then
    echo "setup.sh: refusing to run from inside the install tree (${SLOT_SRC});" >&2
    echo "          run it from a separate checkout instead" >&2
    exit 1
fi
# The trees are rebuilt from this checkout into the release slot on every run,
# so a re-run at the same release refreshes it instead of merging into it.
rm -rf "${REL_PLUGINS:?}"
install -d "${REL_PLUGINS}" "${REL_SRC}"
for plugin in phrame_common phrame_captions phrame_ordering phrame_preconvert phrame_smb; do
    if [[ -d "${REPO_ROOT}/plugins/${plugin}" ]]; then
        cp -a "${REPO_ROOT}/plugins/${plugin}" "${REL_PLUGINS}/"
        find "${REL_PLUGINS}/${plugin}" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
    fi
done
# The web UI is a daemon, so it lives under ${SRC} and sees only that folder on
# its path -- yet it reads the shared plugin library (`plugins.phrame_common`:
# the focus, the exclusion list). A symlink puts the plugins where the daemons
# can import them without a second copy of the code. Adding ${PLUGINS} to the
# path instead would expose `phrame_common` but not `plugins`, and adding
# ${APP_DIR} would shadow the standard library's `venv` module with the release
# tree's `venv/` directory. `plugins/__init__.py` is deliberately not shipped, so
# Python resolves `plugins` as a namespace package; the engine binds the same
# name to the same folder itself (epiframe.plugins.manager).
# test/manual/check-import-paths.sh checks this the way the frame does it.
# The link sits inside the release and names the stable plugins path, so it
# keeps working across releases and rollbacks.
ln -sfn "${CURRENT}/plugins" "${REL_SRC}/plugins"
for daemon in input power smb provision webui; do
    if [[ -d "${REPO_ROOT}/${daemon}" ]]; then
        rm -rf "${REL_SRC:?}/${daemon}"
        cp -a "${REPO_ROOT}/${daemon}" "${REL_SRC}/"
        find "${REL_SRC}/${daemon}" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
    fi
done
# The TPhat hardware libraries (deploy/vendor): the input daemon's TPhat backend
# imports `touchphat`/`cap1xxx`, which are in no apt repo. They go onto the
# daemon's PYTHONPATH (${SRC}) as top-level modules -- see deploy/vendor/README.md.
if [[ -d "${REPO_ROOT}/deploy/vendor" ]]; then
    rm -rf "${REL_SRC:?}/touchphat" "${REL_SRC}/cap1xxx.py"
    cp -a "${REPO_ROOT}/deploy/vendor/touchphat" "${REL_SRC}/"
    install -m 0644 "${REPO_ROOT}/deploy/vendor/cap1xxx.py" "${REL_SRC}/cap1xxx.py"
    find "${REL_SRC}/touchphat" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
fi
# The stable paths become symlinks through the A/B slot. A frame installed
# before they were has them as real directories; their content is regenerated
# from this checkout into the release slot above, so they are replaced, not
# merged -- nothing outside the repo ever lives in them.
for stable in "${PLUGINS}" "${SRC}"; do
    if [[ -d "${stable}" && ! -L "${stable}" ]]; then
        rm -rf "${stable}"
    fi
done
ln -sfn "${CURRENT}/plugins" "${PLUGINS}"
ln -sfn "${CURRENT}/src" "${SRC}"
# The TPhat button board (Cap1166) is on I2C. The i2c-dev module creates the
# /dev/i2c-N nodes that touchphat/cap1xxx open through python3-smbus; Raspberry
# Pi OS does not load it by itself, so without this the TPhat backend cannot
# open the bus. Load it now (so the daemon enabled at the end of this script
# finds the bus on this boot) and register it in modules-load.d (so every boot
# has it). The node is root:i2c 0660 -- the `i2c` group membership above is what
# lets the service user open it.
modprobe i2c-dev 2>/dev/null || true
install -d /etc/modules-load.d
printf '%s\n%s\n' '# phrame: TPhat Cap1166 button board on I2C' 'i2c-dev' \
    > /etc/modules-load.d/phrame-i2c.conf
chown -R --recursive "${PHRAME_USER}:${PHRAME_GROUP}" "${RELEASE_DIR}"
# World-traversable + readable regardless of the ambient umask: the tree is
# open source (no secrets here -- the Drive key lives under /var/lib/phrame at
# 0600), and this keeps it inspectable and the venv usable by any admin.
chmod -R a+rX "${RELEASES}" "${VENV}"
# The pre-convert watcher runs as its own nice'd service (phrame-preconvert.service,
# ADR 0019), not as a background thread of the engine: the engine reads the
# plugin's own config.cfg, so flip in_service there (the repo ships it as 1).
# The release copy, not the stable path: sed -i would replace the symlink.
if [[ -f "${REL_PLUGINS}/phrame_preconvert/config.cfg" ]]; then
    sed -i 's/^in_service=.*/in_service=0/' "${REL_PLUGINS}/phrame_preconvert/config.cfg"
fi

echo "==> configuration"
# The shipped config.cfg is the fleet default (panel size, display, local
# folder). An existing config.cfg is KEPT by default: it carries the frame's
# Drive key path, its sources and any WebUI setting changes, and an update
# must not silently reset them. Per-device values are pushed through the
# fleet config (the phrame-fleet-config repo, devices/<hostname>.yml), not
# through this file; --force-config overwrites deliberately.
if [[ -e "${CONFIG_DIR}/config.cfg" ]] && ((FORCE_CONFIG == 0)); then
    echo "    keeping the existing ${CONFIG_DIR}/config.cfg (--force-config to overwrite)"
else
    install -o "${PHRAME_USER}" -g "${PHRAME_GROUP}" -m 0644 \
        "${REPO_ROOT}/deploy/device/config.cfg" "${CONFIG_DIR}/config.cfg"
fi
# ADR 0018: the engine must not write a log file to the SD card. The empty
# log_files invariant is enforced even on a *kept* config -- it is a fleet-wide
# SD-write budget, not a per-device setting like the sources or the Drive key
# (which the kept config protects). With no log file the engine logs to the
# console (engine patch 0021), i.e. the journal, which lives in RAM.
sed -i 's|^log_files[[:space:]]*=.*|log_files=|' "${CONFIG_DIR}/config.cfg"

echo "==> sudoers (one file per functionality)"
# One sudoers.d fragment per functionality (display, power, ap, wifi, smb) so a
# change to one grant never touches another and each can be read on its own.
# The fragments are staged into the release slot and linked: they belong to the
# release they grant rights for, so a rollback reverts the grants together with
# the code that uses them. The targets stay root-owned (sudo refuses a command
# or include file whose ownership it cannot trust); the symlink is what flips.
install -d "${REL_SUDOERS}"
shopt -s nullglob
for rule in "${REPO_ROOT}/deploy/device/sudoers.d/"*; do
    name="$(basename "$rule")"
    install -o root -g root -m 0440 "$rule" "${REL_SUDOERS}/${name}"
    ln -sfn "${CURRENT}/sudoers/${name}" "/etc/sudoers.d/${name}"
    visudo -c -f "/etc/sudoers.d/${name}"
done
shopt -u nullglob
# the pre-split monolithic fragment, if a frame still has it
rm -f /etc/sudoers.d/phrame

echo "==> systemd units and root helpers"
# The frame's units are gathered under phrame.target (the default boot target),
# so a maintenance boot into multi-user.target does not run the frame. Every
# unit and root helper is staged into the release slot and linked from its
# stable path, so a rollback reverts them together with the code they run --
# the units and the release belong to each other (ADR 0004).
install -d "${REL_UNITS}" "${REL_BIN}"
stage_unit "${REPO_ROOT}/deploy/device/phrame.target" phrame.target
stage_unit "${REPO_ROOT}/deploy/device/phrame-engine.service" phrame-engine.service
stage_unit "${REPO_ROOT}/plugins/phrame_preconvert/phrame-preconvert.service" \
    phrame-preconvert.service
# First-boot provisioning (ADR 0005): ordered before the engine and before the
# bootstrap, and it disables itself once the frame has a network -- enabling it
# on an already provisioned frame is a harmless one-shot check. The unit runs
# through the wrapper rather than the venv directly: on a factory-fresh frame
# the venv does not exist yet, and provisioning is what brings the network up
# so this very script can run. The image installs both too (prepare_rootfs.sh).
stage_bin "${REPO_ROOT}/deploy/device/phrame-provision.sh" phrame-provision.sh 0755
stage_unit "${REPO_ROOT}/provision/phrame_provision/phrame-provision.service" \
    phrame-provision.service
# The resident fim display (the fim_display setting): a wrapper runs fim on the
# shown photo and listens for the engine's reload commands, so a photo change
# re-links the photo and reloads it instead of starting fbi per photo.
stage_bin "${REPO_ROOT}/deploy/device/phrame-fim.sh" phrame-fim.sh 0755
# The welcome image and the status-bar font (ADR 0021: the RPi OS
# Lat2-VGA14.psf.gz has a corrupted 0xC9 glyph -- 'ř' renders as a fragment --
# so fim uses this bundled known-good Latin-2 VGA14 font, public domain, the
# one the original frames used; the wrapper falls back to the system font when
# the bundled one is missing).
install -d "${REL_SHARE}" /usr/local/share/phrame
install -m 0644 "${REPO_ROOT}/deploy/device/phrame-welcome.jpg" \
    "${REL_SHARE}/welcome.jpg"
ln -sfn "${CURRENT}/share/welcome.jpg" /usr/local/share/phrame/welcome.jpg
# The update indicator shown while an update is actively in progress
install -m 0644 "${REPO_ROOT}/deploy/device/phrame-update.jpg" \
    "${REL_SHARE}/update.jpg"
ln -sfn "${CURRENT}/share/update.jpg" /usr/local/share/phrame/update.jpg
install -m 0644 "${REPO_ROOT}/deploy/device/Lat2-VGA14.psf.gz" \
    "${REL_SHARE}/Lat2-VGA14.psf.gz"
ln -sfn "${CURRENT}/share/Lat2-VGA14.psf.gz" \
    /usr/local/share/phrame/Lat2-VGA14.psf.gz
stage_unit "${REPO_ROOT}/deploy/device/phrame-fim.service" phrame-fim.service
# Manual Wi-Fi re-provisioning (the Wifi key / `sudo phrame-ap`): stops the
# slideshow, raises the access point + captive portal, shows the QR on the
# panel and restores the slideshow. The sudoers rule lets the input daemon
# (the Wifi key) run it as root.
stage_bin "${REPO_ROOT}/deploy/device/phrame-ap.sh" phrame-ap 0755
# Cancelling that access point (a press of the same key while it is up): stops
# provisioning, takes the AP down and puts the slideshow back, so the owner can
# leave AP mode from the buttons. Same sudoers fragment grants it.
stage_bin "${REPO_ROOT}/deploy/device/phrame-ap-cancel.sh" phrame-ap-cancel 0755
# The phone web UI's Wi-Fi tab connects to a network through this root helper
# (the unprivileged user can scan/read the Wi-Fi state but not change it); the
# sudoers rule grants `phrame` exactly this command. The passphrase goes in on
# the helper's stdin, never on a command line.
stage_bin "${REPO_ROOT}/deploy/device/phrame-wifi" phrame-wifi 0755
# The Sources tab adds and removes an SMB share through this root helper: it
# writes the 0600 credentials file, installs the generated read-only .mount unit
# and mounts it (ADR 0015). The sudoers rule grants `phrame` exactly this
# command; the password goes in on the helper's stdin, never on a command line.
stage_bin "${REPO_ROOT}/deploy/device/phrame-smb" phrame-smb 0755
# The application update channel (ADR 0004): phrame-update.sh pulls the pinned
# signed revision of the config repo, builds it from that exact revision,
# A/B-swaps the release and health-gates it (rollback + blacklist on failure).
# The timer is jittered + Persistent: an off frame catches up on its next boot.
stage_bin "${REPO_ROOT}/deploy/device/phrame-update.sh" phrame-update.sh 0755
stage_unit "${REPO_ROOT}/deploy/device/phrame-update.service" phrame-update.service
stage_unit "${REPO_ROOT}/deploy/device/phrame-update.timer" phrame-update.timer
# The update display service watches for the update marker and tells fim to
# show the update indicator image while an update is in progress.
stage_bin "${REPO_ROOT}/deploy/device/phrame-update-display.sh" phrame-update-display.sh 0755
stage_unit "${REPO_ROOT}/deploy/device/phrame-update-display.service" phrame-update-display.service

if ((DAEMONS)); then
    stage_unit "${REPO_ROOT}/input/phrame_input/phrame-input.service" \
        phrame-input.service
    stage_unit "${REPO_ROOT}/power/phrame_power/phrame-power.service" \
        phrame-power.service
    stage_unit "${REPO_ROOT}/webui/phrame_webui/phrame-webui.service" \
        phrame-webui.service
    # the daemons run on the system python (the OS layer); their packages live
    # under /opt/phrame/src (plus the plugins symlink above). A drop-in keeps the
    # committed units generic.
    for unit in phrame-input phrame-power phrame-webui; do
        install -d "/etc/systemd/system/${unit}.service.d"
        cat > "/etc/systemd/system/${unit}.service.d/path.conf" <<PATHCONF
[Service]
Environment=PYTHONPATH=${SRC}
PATHCONF
    done
    # The per-device input profile: the committed example IS the product
    # default -- the frames carry both a TPhat button board and a touch screen
    # (backend: [tphat, touch]), with the product's key/zone bindings. A frame
    # with different hardware edits its own copy; an existing profile.yaml is
    # never overwritten. The path the input unit reads (--profile), matching
    # the ansible role's location under phrame_home.
    if [[ ! -f /var/lib/phrame/profile.yaml ]]; then
        install -m 0640 "${REPO_ROOT}/input/profile.example.yaml" \
            /var/lib/phrame/profile.yaml
    fi
    chown "${PHRAME_USER}:${PHRAME_GROUP}" /var/lib/phrame/profile.yaml
    chmod 0640 /var/lib/phrame/profile.yaml
fi

echo "==> read-only access to the photo source"
# The family's folder is owned by their user; the frame must only ever read it
# (a read-only source is a product invariant, ADR 0016). /home/pi has to be
# traversable for the phrame user to reach photos-orig inside it.
PHOTO_SRC="$(sed -n 's/^local_path=//p' "${CONFIG_DIR}/config.cfg" | head -1)"
if [[ -n "${PHOTO_SRC}" && -d "${PHOTO_SRC}" ]]; then
    chmod o+x "$(dirname "${PHOTO_SRC}")" 2>/dev/null || true
    chmod -R o+rX "${PHOTO_SRC}" 2>/dev/null || true
    echo "    ${PHOTO_SRC} is now readable (not writable) by ${PHRAME_USER}"
fi

# The root side of the release stays root-owned: sudo refuses to execute a
# command (or include a sudoers fragment) whose ownership it cannot trust, and
# the helpers and fragments are exactly that. The code the service user runs is
# already its own (chowned above); the stable symlinks are what flip on a
# rollback, and they belong to root either way.
chown -R root:root "${REL_BIN}" "${REL_UNITS}" "${REL_SUDOERS}"

echo "==> reloading systemd"
systemctl daemon-reload

echo "==> migrating app units to phrame.target"
# The app units used to be WantedBy=multi-user.target / timers.target. Remove
# any stale enable symlinks there so a maintenance boot (multi-user.target)
# really does not start the frame; the enable calls below recreate them under
# phrame.target. Idempotent.
for unit in phrame-engine phrame-preconvert phrame-fim phrame-input \
            phrame-power phrame-webui phrame-provision phrame-bootstrap; do
    rm -f "/etc/systemd/system/multi-user.target.wants/${unit}.service"
done
rm -f /etc/systemd/system/timers.target.wants/phrame-update.timer

# The resident fim display is enabled only when the engine uses it
# (fim_display=1); on the fbi display it must not fight for the framebuffer.
FIM_DISPLAY="$(sed -n 's/^fim_display=//p' "${CONFIG_DIR}/config.cfg" | head -1)"

if ((START)); then
    echo "==> enabling + starting the engine and the watcher"
    systemctl enable --now phrame-engine.service phrame-preconvert.service
    if [[ "${FIM_DISPLAY}" == "1" ]]; then
        systemctl enable --now phrame-fim.service
    fi
    if ((DAEMONS)); then
        echo "==> enabling + starting the input/power daemons"
        systemctl enable --now phrame-input.service phrame-power.service phrame-webui.service
    fi
else
    echo "==> enabled (not started, --no-start)"
    systemctl enable phrame-engine.service phrame-preconvert.service
    if [[ "${FIM_DISPLAY}" == "1" ]]; then
        systemctl enable phrame-fim.service
    fi
    if ((DAEMONS)); then
        systemctl enable phrame-input.service phrame-power.service phrame-webui.service
    fi
fi
# Provisioning is enabled but never started here: on first boot it runs
# before the engine (its QR owns the panel), and on an already provisioned
# frame it short-circuits to "network ready" and disables itself.
systemctl enable phrame-provision.service
# The update timer is enabled (not started now: its first run is 10 min after
# boot, and an update right after an install would be a no-op anyway).
systemctl enable phrame-update.timer
# phrame.target is the default boot target: a frame booted into multi-user.target
# alone is the maintenance mode (the OS is up, the frame is not). systemctl
# refuses to operate on a linked unit file, and phrame.target is a symlink
# through the A/B slot, so the default link is made directly -- the same thing
# `set-default` does, pointing at the stable path instead of a fragment.
if ! systemctl set-default phrame.target 2>/dev/null; then
    ln -sfn /etc/systemd/system/phrame.target /etc/systemd/system/default.target
fi

echo "==> done. Check: systemctl status phrame-engine; journalctl -u phrame-engine -n 50"