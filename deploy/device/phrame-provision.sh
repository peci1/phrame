#!/bin/bash
# phrame-provision.sh -- run first-boot Wi-Fi provisioning (ADR 0005).
#
# The one place phrame does not run from the production venv. A factory-fresh
# frame has no venv -- deploy/device/setup.sh builds it, and that is what this
# unit runs *before*: provisioning is what brings the network up so the
# bootstrap can pull the repository. Chicken and egg, and provisioning has to
# win it, so it runs on whichever interpreter exists:
#
#   * the venv, once the application is installed (the normal case: the unit is
#     enabled but short-circuits to "network ready" on a provisioned frame);
#   * the system python on a frame that has never had one.
#
# That second case is safe only because the provisioning code imports nothing
# beyond the standard library, segno and Pillow -- and the image installs those
# two with apt (deploy/image/prepare_rootfs.sh) precisely so this script can run
# before any venv exists. test/unit/test_provision_first_boot.py pins that
# import list: a provisioning change that reaches for a venv-only dependency
# would silently break first boot on a frame that has no network yet, which is
# the one moment nobody can fix it remotely.
set -euo pipefail

# Overridable for tests; the defaults are the installed layout.
VENV_PYTHON="${PHRAME_PROVISION_PYTHON:-/opt/phrame/venv/bin/python}"
SYSTEM_PYTHON="${PHRAME_PROVISION_SYSTEM_PYTHON:-/usr/bin/python3}"
# Where setup.sh and prepare_rootfs.sh put the package tree.
SRC="${PHRAME_PROVISION_SRC:-/opt/phrame/src}"

if [[ -x "${VENV_PYTHON}" ]]; then
    python="${VENV_PYTHON}"
else
    # Not a warning: on a first boot this is the expected branch.
    python="${SYSTEM_PYTHON}"
fi

# The unit sets PYTHONPATH too; honour it when it does, default to the installed
# tree when this script is run by hand.
export PYTHONPATH="${SRC}${PYTHONPATH:+:${PYTHONPATH}}"

exec "${python}" -m provision.phrame_provision "$@"