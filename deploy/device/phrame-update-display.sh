#!/bin/bash
#
# phrame-update-display.sh -- show the update indicator during an active update.
#
# The update script (phrame-update.sh) creates a marker file when it begins
# actual work (not during the initial "checking" phase). This watcher takes
# the panel over while the marker exists: it stops the resident fim service
# and runs the very same phrame-fim.sh script under a transient systemd unit
# with PHRAME_DISPLAY_PHOTO pointing at the update image; when the marker goes
# away it stops that transient unit and starts the resident service back, so
# the panel returns to the photo.
#
# Why a second fim instead of a command to the resident one: fim shows only
# the file it was started with and its command language has no way to switch
# files (no "load"/"open"; only reload/chdir/next/prev/pushdir -- verified
# against the shipped fim 0.7.1, which silently ignores anything else). The
# resident fim must therefore keep showing the display target it was started
# with (the engine's re-link + reload protocol); the update screen is shown by
# running fim on the update image instead -- the same mechanism the welcome
# placeholder uses.
#
# The transient unit (phrame-update-fim.service, via systemd-run --collect)
# keeps every fim instance inside a systemd cgroup: stopping it tears down fim
# and its command listener together, so port 9999 is free again when the
# resident service starts (an orphaned listener would blind the engine's
# reloads for the rest of the update).
#
# Failure modes covered:
# - the watcher dies mid-update: its exit trap hands the panel back, so the
#   resident service owns the display whenever no watcher is running;
# - the marker is left behind (the updater was killed before its cleanup
#   trap ran): the marker carries a start timestamp; older than
#   STALE_SECONDS the watcher treats it as abandoned and restores the photo.
#
# This runs as a systemd service (phrame-update-display.service), enabled on
# fim frames only -- the update screen needs fim to be shown.

set -euo pipefail

UPDATE_MARKER=/run/phrame/update-in-progress
UPDATE_IMAGE=/usr/local/share/phrame/update.jpg
FIM_SERVICE=phrame-fim.service
UPDATE_FIM_UNIT=phrame-update-fim.service
FIM_SCRIPT=/usr/local/bin/phrame-fim.sh
# A marker older than this is treated as abandoned (the updater died before
# its cleanup trap). A full update -- converge, install, health gate -- takes
# well under an hour even on the slow frames (the health window alone is 5
# minutes); two hours leaves ample room and still un-sticks a dead updater.
STALE_SECONDS=7200

log() { echo "phrame-update-display: $*"; }

# The watcher holds the panel (the transient unit runs the update image).
TAKEN_OVER=0
# The update image was reported missing once already (no 2-second log spam).
IMAGE_WARNED=0
# A stale marker was reported once already (same).
STALE_WARNED=0

restore() {
    TAKEN_OVER=0
    systemctl stop "$UPDATE_FIM_UNIT" 2>/dev/null || true
    systemctl start "$FIM_SERVICE" 2>/dev/null || true
    log "update screen cleared; resident display restored"
}

cleanup() {
    if [ "$TAKEN_OVER" -eq 1 ]; then
        restore
    fi
}
trap cleanup EXIT
trap 'cleanup; exit 0' TERM INT

# The marker holds "started=<ISO-8601>"; print its age in seconds. An
# unreadable marker counts as ancient (treat as abandoned).
marker_age() {
    local started began
    started="$(sed -n 's/^started=//p' "$UPDATE_MARKER" 2>/dev/null | head -1)"
    if [ -z "$started" ]; then
        echo 999999
        return 0
    fi
    began="$(date -d "$started" +%s 2>/dev/null)" || began=""
    if [ -z "$began" ]; then
        echo 999999
        return 0
    fi
    echo $(( $(date +%s) - began ))
}

takeover() {
    if [ ! -f "$UPDATE_IMAGE" ]; then
        if [ "$IMAGE_WARNED" -eq 0 ]; then
            log "WARNING: update image missing ($UPDATE_IMAGE); not taking over"
            IMAGE_WARNED=1
        fi
        return 1
    fi
    # A transient left over from a dead watcher would collide on the unit
    # name; clear it first (no-op when none runs).
    systemctl stop "$UPDATE_FIM_UNIT" 2>/dev/null || true
    # Stop the resident display first: its command listener must release the
    # port, and two fims on one panel would fight over the framebuffer.
    systemctl stop "$FIM_SERVICE" || true
    local _
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        systemctl is-active --quiet "$FIM_SERVICE" || break
        sleep 1
    done
    # The same startup script the service uses, showing the update image: one
    # copy of fim's environment (HOME/TERM/FBFONT) and flags.
    systemd-run --unit=phrame-update-fim --collect \
        -p Environment="PHRAME_DISPLAY_PHOTO=$UPDATE_IMAGE" \
        "$FIM_SCRIPT"
    log "showing the update screen"
}

while true; do
    if [ -f "$UPDATE_MARKER" ]; then
        age="$(marker_age)"
        if [ "$age" -lt "$STALE_SECONDS" ]; then
            if [ "$TAKEN_OVER" -eq 0 ]; then
                if takeover; then
                    TAKEN_OVER=1
                fi
            fi
        else
            if [ "$STALE_WARNED" -eq 0 ]; then
                log "stale update marker (age ${age}s); treating as abandoned"
                STALE_WARNED=1
            fi
            if [ "$TAKEN_OVER" -eq 1 ]; then
                restore
            fi
        fi
    else
        if [ "$TAKEN_OVER" -eq 1 ]; then
            restore
        fi
    fi
    sleep 2
done