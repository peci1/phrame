#!/bin/bash
#
# phrame-update-display.sh -- show the update indicator during an active update.
#
# The update script (phrame-update.sh) creates a marker file when it begins
# actual work (not during the initial "checking" phase). This script watches
# for that marker and tells fim to show the update image while it's present,
# then restores the normal photo when the update completes.
#
# This runs as a separate systemd service (phrame-update-display.service) that
# starts with the frame and runs continuously.

set -euo pipefail

FIM_PORT=9999
UPDATE_MARKER=/run/phrame/update-in-progress
UPDATE_IMAGE=/usr/local/share/phrame/update.jpg
PHOTO=/var/lib/phrame/data/photo.jpg

# Send a command to fim
send_fim_command() {
    local cmd="$1"
    echo "$cmd" | nc -q 0 127.0.0.1 "$FIM_PORT" 2>/dev/null || true
}

# Show the update image
show_update() {
    if [ -f "$UPDATE_IMAGE" ]; then
        send_fim_command "load('$UPDATE_IMAGE')"
    fi
}

# Restore the normal photo
restore_photo() {
    if [ -f "$PHOTO" ]; then
        send_fim_command "load('$PHOTO')"
    fi
}

# Check if fim is running
fim_running() {
    pgrep -x fim >/dev/null 2>&1
}

# Wait for fim to be ready
wait_for_fim() {
    local timeout=30
    local elapsed=0
    while ! fim_running && [ $elapsed -lt $timeout ]; do
        sleep 1
        elapsed=$((elapsed + 1))
    done
}

# Main loop: check for update marker every 2 seconds
UPDATE_SHOWN=0

while true; do
    if [ -f "$UPDATE_MARKER" ]; then
        # Update is in progress
        if [ $UPDATE_SHOWN -eq 0 ]; then
            # Wait for fim to be ready before trying to show update
            wait_for_fim
            if fim_running; then
                show_update
                UPDATE_SHOWN=1
            fi
        fi
    else
        # No update in progress
        if [ $UPDATE_SHOWN -eq 1 ]; then
            # Update just finished, restore the photo
            if fim_running; then
                restore_photo
            fi
            UPDATE_SHOWN=0
        fi
    fi
    sleep 2
done