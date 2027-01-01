#!/usr/bin/env bash
#
# setup.sh -- thin wrapper around the Ansible release role (ADR 0023).
#
# The application install itself lives in deploy/ansible/roles/release (the
# migrated installer, tag: release); this script keeps the manual-install CLI
# and maps it onto the playbook, so any hand-run install path keeps working
# while the updater and the bootstrap invoke the playbook directly.
#
# Runs ON the device (as root, or via sudo). It is idempotent: a frame that is
# already set up changes nothing.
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

if [[ "$(id -u)" -ne 0 ]]; then
    echo "setup.sh: must run as root (sudo $0 ...)" >&2
    exit 1
fi

command -v ansible-playbook >/dev/null 2>&1 || {
    echo "setup.sh: ansible-playbook not found (apt install ansible-core)" >&2
    exit 1
}

PLAYBOOK_ARGS=(
    -i "${REPO_ROOT}/deploy/ansible/inventory/localhost.ini"
    "${REPO_ROOT}/deploy/ansible/site.yml"
    --tags release
    -e "phrame_repo_root=${REPO_ROOT}"
    -e "phrame_engine_tarball=${ENGINE_TARBALL}"
)
if [[ -n "${REV}" ]]; then PLAYBOOK_ARGS+=(-e "phrame_release_rev=${REV}"); fi
if ((START == 0)); then PLAYBOOK_ARGS+=(-e "phrame_start=false"); fi
if ((DAEMONS == 0)); then PLAYBOOK_ARGS+=(-e "phrame_install_daemons=false"); fi
if ((FORCE_CONFIG == 1)); then PLAYBOOK_ARGS+=(-e "phrame_force_config=true"); fi

echo "==> ansible-playbook (release channel): ${PLAYBOOK_ARGS[*]}"
exec ansible-playbook "${PLAYBOOK_ARGS[@]}"