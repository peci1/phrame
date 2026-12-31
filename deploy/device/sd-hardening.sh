#!/bin/bash
# sd-hardening.sh -- apply the SD-card write budget (ADR 0018) to a live frame.
#
# Idempotent; run as root on the device (or via ansible, which carries the
# same steps). Every step is a no-op when already done:
#
#   1. journald volatile + capped (no persistent journal on the card)
#   2. rsyslog disabled (journald is the only logger)
#   3. zram swap replaces the SD-card swapfile (dphys-swapfile)
#
# Usage: sudo deploy/device/sd-hardening.sh
set -eu

HERE="$(cd "$(dirname "$0")" && pwd)"
FILES="$HERE/files"

echo "== 1. journald: volatile, capped (ADR 0018)"
install -D -m 0644 "$FILES/journald-volatile.conf" \
    /etc/systemd/journald.conf.d/50-phrame-volatile.conf
systemctl restart systemd-journald
# the persistent journal directory is not created any more; remove any remnant
if [ -d /var/log/journal ]; then
    rm -rf /var/log/journal
    echo "   removed /var/log/journal"
fi

echo "== 2. rsyslog: disabled (journald is the only logger)"
if systemctl cat rsyslog.service >/dev/null 2>&1; then
    # disable and stop are separate commands: on Stretch's systemd 232
    # `disable --now` disabled but left the unit running (bench-verified)
    systemctl disable rsyslog 2>/dev/null || true
    systemctl stop rsyslog 2>/dev/null || true
    echo "   rsyslog disabled"
else
    echo "   rsyslog not installed -- nothing to do"
fi

echo "== 3. swap: zram, not the SD card"
install -m 0755 "$FILES/phrame-zram.sh" /usr/local/sbin/phrame-zram
install -D -m 0644 "$FILES/phrame-zram.service" \
    /etc/systemd/system/phrame-zram.service
systemctl daemon-reload
systemctl enable --now phrame-zram.service
# dphys-swapfile: never create the SD swapfile again, drop the current one
if [ -f /etc/dphys-swapfile ]; then
    sed -i 's/^CONF_SWAPSIZE=.*/CONF_SWAPSIZE=0/' /etc/dphys-swapfile
    grep -q '^CONF_SWAPSIZE=0' /etc/dphys-swapfile || \
        echo 'CONF_SWAPSIZE=0' >> /etc/dphys-swapfile
fi
if [ -e /var/swap ]; then
    swapoff /var/swap 2>/dev/null || true
    rm -f /var/swap
    echo "   removed /var/swap"
fi

echo "== result"
swapon --show 2>/dev/null || true
journalctl --header 2>/dev/null | grep -i 'storage' || true
echo "done -- ADR 0018 applied"
