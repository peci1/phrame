#!/bin/sh
# phrame-zram -- RAM-backed swap so the SD card never carries swap traffic
# (ADR 0018: "Swap is zram, never the SD card").
#
# Installed to /usr/local/sbin/phrame-zram; driven by phrame-zram.service.
# Idempotent: setup on an active zram device is a no-op, teardown of an
# absent one is a no-op.
set -eu

DEV=/dev/zram0
SYS=/sys/block/zram0
SIZE_MB="${PHRAME_ZRAM_MB:-150}"
# lz4 when the kernel has it, else whatever the kernel prefers (the current
# algorithm is the one in brackets, e.g. "[lzo] lz4 ").
pick_algorithm() {
    if [ -r "$SYS/comp_algorithm" ]; then
        algos=$(cat "$SYS/comp_algorithm")
        case "$algos" in
            *lz4*) echo lz4; return ;;
        esac
        echo "$algos" | tr -d '[]' | awk '{print $1}'
    fi
}

case "${1:-setup}" in
setup)
    [ -e "$DEV" ] || modprobe zram
    [ -e "$DEV" ] || { echo "phrame-zram: no $DEV and modprobe failed" >&2; exit 1; }
    # already active? (disksize 0 means unconfigured)
    if [ "$(cat "$SYS/disksize" 2>/dev/null || echo 0)" != "0" ] && swapon --show="$DEV" >/dev/null 2>&1; then
        exit 0
    fi
    alg=$(pick_algorithm)
    [ -n "$alg" ] && echo "$alg" > "$SYS/comp_algorithm" 2>/dev/null || true
    echo $((SIZE_MB * 1024 * 1024)) > "$SYS/disksize"
    mkswap "$DEV" >/dev/null
    # high priority: zram is preferred over any SD swapfile that lingers
    swapon -p 100 "$DEV"
    ;;
teardown)
    if swapon --show="$DEV" >/dev/null 2>&1; then
        swapoff "$DEV"
    fi
    [ -e "$SYS/disksize" ] && echo 1 > "$SYS/reset" 2>/dev/null || true
    ;;
*)
    echo "usage: phrame-zram {setup|teardown}" >&2
    exit 2
    ;;
esac
