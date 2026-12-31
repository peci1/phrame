#!/bin/bash
# Cancel a running provisioning access point and get back to the slideshow.
# This is the Wi-Fi key's long press while the AP is up: it stops provisioning,
# takes the access point down and puts the slideshow back. Run as root
# (sudoers-phrame-ap grants it); the input daemon runs it through `sudo -n`.
#
# Deliberately self-contained: it does not rely on `phrame-ap`'s own cleanup,
# because it stops that script too -- so it converges to "access point down,
# slideshow running" whatever state the session is in, including one that has
# barely started (cancelling before provisioning has raised the AP still works,
# because the phrame-ap script itself is stopped before it gets that far).
#
# Every step is best effort (`|| true`): a session that is already gone, or a
# unit that is already running, only errors, and the end state is what matters.
set -u
log() { echo "phrame-ap-cancel: $*"; }

[[ $(id -u) -eq 0 ]] || { log "must run as root"; exit 1; }

# Stop provisioning and the phrame-ap script that owns it. The `$` anchor keeps
# the second pattern from matching phrame-ap-cancel itself.
pkill -f "phrame_provision --manual" 2>/dev/null || true
pkill -f "/usr/local/bin/phrame-ap$" 2>/dev/null || true

# The AP's own DHCP/DNS server (provisioning would not get to stop it), then
# the access point itself: a lingering Hotspot profile or dnsmasq would keep
# the radio in AP mode.
pkill -f "/run/phrame-hotspot-dnsmasq.conf" 2>/dev/null || true
nmcli connection down Hotspot 2>/dev/null || true
nmcli connection delete Hotspot 2>/dev/null || true

# Free the panel (the provisioning QR's fbi) and put the slideshow back, in the
# same order phrame-ap.sh restores it.
pkill -KILL -x fbi 2>/dev/null || true
systemctl start phrame-fim.service 2>/dev/null || true
systemctl start phrame-engine.service 2>/dev/null || true

log "access point down; slideshow restored"