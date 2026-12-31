#!/bin/bash
# Manual Wi-Fi re-provisioning: raise the access point, serve the captive
# portal and show its QR on the panel until the owner submits credentials (or
# gives up), then connect. This is the "Wifi key" action and the command an
# owner runs to move a *configured* frame to a different network.
#
# The difference from first boot (phrame-provision.service) is who owns the
# panel: here the slideshow is already running, so this stops the engine and
# the resident fim display to free the framebuffer for the provisioning QR,
# runs the AP flow, and then puts the slideshow back exactly as it was. It is
# the only path that may run on a frame that already has a network -- the
# state machine itself only raises an AP by itself for a frame with no network
# configured at all (provision/phrame_provision/ops.py network_configured).
#
# Runs as root (the QR is shown with fbi directly, and it drives systemctl).
set -u

log() { echo "phrame-ap: $*"; }
fail() { log "FAIL: $*"; exit 1; }

[[ $(id -u) -eq 0 ]] || fail "must run as root (drives systemctl, shows the QR as root)"

VENV_PYTHON=/opt/phrame/venv/bin/python
PROVISION_SRC=/opt/phrame/src
ENGINE_UNIT=phrame-engine.service
FIM_UNIT=phrame-fim.service

# Remember what was running so the slideshow comes back exactly as it was.
engine_was_running=0
fim_was_running=0
systemctl is-active --quiet "${ENGINE_UNIT}" && engine_was_running=1
systemctl is-active --quiet "${FIM_UNIT}" && fim_was_running=1

log "stopping the slideshow to free the panel"
systemctl stop "${ENGINE_UNIT}" "${FIM_UNIT}" 2>/dev/null || true

# --manual: force the access point and keep phrame-provision.service enabled
# (a manual run is not first boot). The panel QR is shown with fbi; fim is
# stopped above, so the two never fight for the framebuffer.
PYTHONPATH="${PROVISION_SRC}" "${VENV_PYTHON}" -m provision.phrame_provision --manual
rc=$?

# Clear the provisioning QR before the resident display takes the panel back,
# or fim and a leftover fbi would fight for the framebuffer.
pkill -KILL -x fbi 2>/dev/null || true

if (( fim_was_running )); then
    log "restoring the fim display"
    systemctl start "${FIM_UNIT}" 2>/dev/null || true
fi
if (( engine_was_running )); then
    log "restoring the slideshow"
    systemctl start "${ENGINE_UNIT}" 2>/dev/null || true
fi

log "done (provisioning exit ${rc})"
exit "${rc}"