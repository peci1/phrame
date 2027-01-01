#!/usr/bin/env bash
#
# Prepare the root filesystem of a Raspberry Pi OS Lite image for phrame.
#
# Run on a build host (or a Pi) against the MOUNTED ROOT PARTITION of the
# image. It chroots into the image to create the unprivileged service user,
# install the base packages, set the locale/timezone and point systemd at the
# hardware watchdog, then trims the units a frame does not need and sets the
# hostname. The boot-partition files are the sibling's job: prepare_boot.sh
# writes the fleet-config-driven user-data / network-config and manages the
# generated config.txt block (watchdog overlay, I2C, panel timing); the
# seeded application slot and the per-device input profile stay manual --
# see README.md and docs/build-image.md. prepare.sh runs both halves with
# one command; this script is only the rootfs half.
#
# The same trim and hostname can be applied to a running frame (the one a
# reflash would otherwise have to redo) with --live; everything else in the
# image path is idempotent and safe to re-run.
#
# The effects are confirmed on the frame Pi; this script is shellcheck-clean
# but its runtime behaviour is hardware-verified, not host-tested.
#
# usage: prepare_rootfs.sh <mounted-image-root> [hostname]   full provision + trim
#        prepare_rootfs.sh --tail <mounted-image-root> [hostname]  trim only, no provision
#        prepare_rootfs.sh --live [hostname]               trim only, on the running frame
set -euo pipefail

# Everything below this line needs root (chroot, install, symlinks, sysctl).
# Run it as yourself -- prepare.sh and standalone invocations both work -- and
# the script elevates right here, so the caller's session (and its keyring,
# which the boot half needs) is never wrapped in sudo.
if [[ "${EUID}" -ne 0 && -z "${_PHRAME_ROOTFS_ELEVATED:-}" ]]; then
    export _PHRAME_ROOTFS_ELEVATED=1
    exec sudo -- "$0" "$@"
fi

LIVE=0
TAIL_ONLY=0
while :; do
    case "${1:-}" in
        --live)
            LIVE=1
            TAIL_ONLY=1
            shift
            IMAGE_ROOT="/"
            ;;
        --tail)
            TAIL_ONLY=1
            shift
            IMAGE_ROOT="${1:?usage: prepare_rootfs.sh --tail <mounted-image-root> [hostname]}"
            shift
            ;;
        *)
            break
            ;;
    esac
done
if [[ -z "${IMAGE_ROOT:-}" ]]; then
    IMAGE_ROOT="${1:?usage: prepare_rootfs.sh <mounted-image-root> [hostname] | --tail <root> [hostname] | --live [hostname]}"
    shift
fi
DEVICE_HOSTNAME="${1:-}"
PHRAME_USER="phrame"
PHRAME_GROUP="phrame"
LOCALE="cs_CZ.UTF-8"
TIMEZONE="Europe/Prague"
WATCHDOG_SEC=15

if [[ "${IMAGE_ROOT}" != "/" ]]; then
    [[ -f "${IMAGE_ROOT}/etc/os-release" ]] || {
        echo "prepare_rootfs.sh: ${IMAGE_ROOT} is not a root filesystem" >&2
        exit 1
    }
fi

MOUNTS=()
cleanup() {
    # Unmount what we bind-mounted, innermost first; ignore already-gone ones.
    local i
    for ((i = ${#MOUNTS[@]} - 1; i >= 0; i--)); do
        umount "${MOUNTS[$i]}" 2>/dev/null || true
    done
}
trap cleanup EXIT

bind_mount() {
    mount --bind "$1" "$2"
    MOUNTS+=("$2")
}

in_image() {
    chroot "${IMAGE_ROOT}" /bin/bash -euo pipefail -c "$1"
}

# --- boot trim + hostname (work on ${IMAGE_ROOT}, image or live) ----------
#
# Units a frame does not need. Masked (a symlink to /dev/null) so they cannot
# start even as a dependency of a target that is pulled in: cloud-init re-runs
# on every boot (~24 s here) and rfkill/bluetooth/alsa are dead weight on a
# photo frame. Masking is idempotent and reversible (remove the symlink).
TRIM_MASK=(
    cloud-init.service
    cloud-init-local.service
    cloud-init-config.service
    cloud-init-main.service
    cloud-init-network.service
    cloud-init-final.service
    cloud-init-seed.service
    cloud-init-hotplugd.socket
    rpi-resize-swap-file.service
    systemd-rfkill.service
    systemd-rfkill.socket
    bluetooth.target
    alsa-restore.service
    alsa-state.service
    alsa-utils.service
    sound.target
    # A login prompt on the panel is never wanted, so getty is masked: no prompt
    # and no getty cursor over the photo fim draws. The kernel console token
    # itself stays on the cmdline -- the frame needs it to boot (panel_console).
    getty@tty1.service
    console-getty.service
)
# Units that only block or idle at boot: removed from their wants/ symlinks
# (what `systemctl disable` does) rather than masked, so a future re-enable is
# one `systemctl enable` away. avahi-daemon is deliberately NOT touched.
TRIM_DISABLE=(
    NetworkManager-wait-online.service
    serial-getty@ttyAMA0.service
    serial-getty@ttyS0.service
)
# Generated units: rpi-swap-generator rewrites these into /run on every
# reload, so unit_exists() never sees them and they cannot go in TRIM_MASK.
# The zram writeback timer/service target the on-card swapfile this image
# does not have, and once rpi-resize-swap-file.service is masked above they
# fail outright -- the timer fires 3 h after boot and lands in failed state.
# A mask symlink under /etc/systemd/system outranks the generator's copy
# under /run/systemd/generator, so the mask survives every reload.
TRIM_MASK_GENERATED=(
    rpi-zram-writeback.timer
    rpi-zram-writeback.service
)

unit_exists() {
    local unit="$1" d
    for d in \
        "${IMAGE_ROOT}/usr/lib/systemd/system" \
        "${IMAGE_ROOT}/lib/systemd/system" \
        "${IMAGE_ROOT}/usr/lib/systemd/user"; do
        [[ -e "${d}/${unit}" ]] && return 0
    done
    return 1
}

# Drop every enablement symlink for a unit (the `systemctl disable` effect).
disable_unit() {
    local unit="$1"
    find "${IMAGE_ROOT}/etc/systemd/system" -name "${unit}" -type l \
        -delete 2>/dev/null || true
}

mask_unit() {
    local unit="$1"
    unit_exists "${unit}" || return 0
    disable_unit "${unit}"
    ln -sfn /dev/null "${IMAGE_ROOT}/etc/systemd/system/${unit}"
}

boot_trim() {
    local unit
    for unit in "${TRIM_MASK[@]}"; do mask_unit "${unit}"; done
    for unit in "${TRIM_MASK_GENERATED[@]}"; do
        disable_unit "${unit}"
        ln -sfn /dev/null "${IMAGE_ROOT}/etc/systemd/system/${unit}"
    done
    for unit in "${TRIM_DISABLE[@]}"; do disable_unit "${unit}"; done
}

# Keep the kernel console on tty1 -- the frame does not boot without it.
#
# RPiOS ships `console=tty1` in the stock cmdline and this Zero W needs it: with
# only the serial console (`console=serial0`) the kernel stalls early in boot,
# below systemd -- the journal stays empty, the network never comes up and the
# panel freezes on the firmware logo. An earlier revision of this function
# stripped `console=tty1` to keep the panel clean for fim; that is what hung the
# boot (ADR 0022, amended).
#
# Panel cleanliness is achieved differently: getty@tty1 / console-getty are
# masked in boot_trim, so no login prompt appears, and fim draws the photo over
# the otherwise-idle console. This function now only ensures the token is
# present, so a frame whose cmdline lost it is healed rather than left hanging.
panel_console() {
    local file
    for file in \
        "${IMAGE_ROOT}/boot/firmware/cmdline.txt" \
        "${IMAGE_ROOT}/boot/cmdline.txt"; do
        [[ -f "${file}" ]] || continue
        grep -qE '(^|[[:space:]])console=tty1([[:space:]]|$)' "${file}" ||
            sed -i '1s/[[:space:]]*$/ console=tty1/' "${file}"
    done
}

# RPi OS prints kernel error messages to tty1 -- the framebuffer console on the
# panel (/etc/sysctl.d/98-rpi.conf sets the console loglevel to 3). Whenever the
# slideshow is down -- the access-point switch, a restart -- fbcon reclaims the
# panel and those messages scroll over it for the length of the switch. A sysctl
# file numbered above 98-rpi.conf wins; console loglevel 1 prints emergencies
# only. On a live frame it is applied at once; on an image it is baked in and
# systemd-sysctl applies it at boot.
quiet_kernel_console() {
    local here
    here="$(cd "$(dirname "$0")/.." && pwd)"
    install -D -m 0644 "${here}/device/files/phrame-sysctl.conf" \
        "${IMAGE_ROOT}/etc/sysctl.d/99-phrame.conf"
    if ((LIVE)); then
        sysctl -q -p "${IMAGE_ROOT}/etc/sysctl.d/99-phrame.conf" || true
    fi
}

# The TPhat input board is a capacitive controller on the ARM I2C bus
# (/dev/i2c-1); the input daemon's TPhat backend drives it over I2C. RPi OS
# ships the bus disabled, so without this line the board is invisible and the
# input daemon's TPhat backend dies at startup. Idempotent: uncomment the stock
# line, or append it if the config has no such line at all.
#
# With prepare_boot.sh (via prepare.sh) the fleet config's boot: section
# manages the same line inside the generated config.txt block (inserted in the
# general section, before any [section] header, so the lines are not scoped to
# one model); this stays the fallback for --tail/--live runs, which have no
# fleet checkout.
i2c_arm() {
    local file
    for file in \
        "${IMAGE_ROOT}/boot/firmware/config.txt" \
        "${IMAGE_ROOT}/boot/config.txt"; do
        [[ -f "${file}" ]] || continue
        if grep -qE '^[[:space:]]*dtparam=i2c_arm=on[[:space:]]*$' "${file}"; then
            continue
        elif grep -qE '^[[:space:]]*#[[:space:]]*dtparam=i2c_arm=on[[:space:]]*$' "${file}"; then
            sed -i -E 's/^([[:space:]]*)#[[:space:]]*dtparam=i2c_arm=on[[:space:]]*$/\1dtparam=i2c_arm=on/' "${file}"
        else
            printf '\n# phrame: the TPhat input board is on the ARM I2C bus.\ndtparam=i2c_arm=on\n' >> "${file}"
        fi
    done
}

set_hostname() {
    local name="$1"
    [[ -n "${name}" ]] || return 0
    printf '%s\n' "${name}" > "${IMAGE_ROOT}/etc/hostname"
    # Point the 127.0.1.1 hosts entry at the new name so sudo and local
    # resolution agree with it (the old image says "raspberrypi").
    if grep -q '^127\.0\.1\.1' "${IMAGE_ROOT}/etc/hosts" 2>/dev/null; then
        sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t${name}/" "${IMAGE_ROOT}/etc/hosts"
    else
        printf '127.0.1.1\t%s\n' "${name}" >> "${IMAGE_ROOT}/etc/hosts"
    fi
    if ((LIVE)); then
        hostnamectl set-hostname "${name}" 2>/dev/null || true
    fi
}

# SD-card write budget (ADR 0018). Same steps as deploy/device/sd-hardening.sh;
# plain file operations, so they apply both to the mounted image and (via
# IMAGE_ROOT=/) to a live frame. Idempotent.
sd_budget() {
    local here files
    here="$(cd "$(dirname "$0")/.." && pwd)"
    files="${here}/device/files"
    [[ -d "${files}" ]] || { echo "prepare_rootfs.sh: missing ${files}" >&2; exit 1; }
    # 1. journald volatile + capped: the journal lives in /run, never on the card
    install -D -m 0644 "${files}/journald-volatile.conf" \
        "${IMAGE_ROOT}/etc/systemd/journald.conf.d/50-phrame-volatile.conf"
    rm -rf "${IMAGE_ROOT}/var/log/journal"
    # 2. rsyslog: journald is the only logger (RPi OS Lite does not ship it; the
    #    drop-in also covers images derived from distros that do)
    rm -f "${IMAGE_ROOT}/etc/systemd/system/multi-user.target.wants/rsyslog.service"
    # 3. zram swap instead of the SD-card swapfile. zram is compressed RAM --
    #    it never writes to the card -- so it stays; only the on-card swapfile
    #    is removed. rpi-resize-swap-file is masked in boot_trim() so it cannot
    #    recreate /var/swap on the next boot.
    install -D -m 0755 "${files}/phrame-zram.sh" \
        "${IMAGE_ROOT}/usr/local/sbin/phrame-zram"
    install -D -m 0644 "${files}/phrame-zram.service" \
        "${IMAGE_ROOT}/etc/systemd/system/phrame-zram.service"
    install -d "${IMAGE_ROOT}/etc/systemd/system/swap.target.wants"
    ln -sf ../phrame-zram.service \
        "${IMAGE_ROOT}/etc/systemd/system/swap.target.wants/phrame-zram.service"
    if [[ -f "${IMAGE_ROOT}/etc/dphys-swapfile" ]]; then
        sed -i 's/^CONF_SWAPSIZE=.*/CONF_SWAPSIZE=0/' "${IMAGE_ROOT}/etc/dphys-swapfile"
        grep -q '^CONF_SWAPSIZE=0' "${IMAGE_ROOT}/etc/dphys-swapfile" || \
            echo 'CONF_SWAPSIZE=0' >> "${IMAGE_ROOT}/etc/dphys-swapfile"
    fi
    swapoff "${IMAGE_ROOT}/var/swap" 2>/dev/null || true
    rm -f "${IMAGE_ROOT}/var/swap"
}

# The tail of both paths: SD budget, boot trim, hostname. Idempotent, so it is
# safe to run on an image that was already customised, on a live frame, or both.
run_tail() {
    echo "==> SD-card write budget (ADR 0018)"
    sd_budget
    echo "==> boot trim"
    boot_trim
    echo "==> panel console"
    panel_console
    echo "==> kernel console loglevel"
    quiet_kernel_console
    echo "==> ARM I2C bus (TPhat input)"
    i2c_arm
    echo "==> hostname: ${DEVICE_HOSTNAME:-<unchanged>}"
    set_hostname "${DEVICE_HOSTNAME}"
}

if ((TAIL_ONLY)); then
    # --tail / --live: bring the target to the SD/trim/hostname state without
    # re-running provisioning (user, packages, locale, watchdog). On a live
    # frame these were applied at flash time; on an image they were applied by
    # a previous full run. The steps below are idempotent either way.
    run_tail
    if ((LIVE)); then
        systemctl daemon-reload
    fi
    echo "==> done"
    exit 0
fi

# ---- full provisioning against the offline image -------------------------
echo "==> bind-mounting pseudo-filesystems"
bind_mount /dev "${IMAGE_ROOT}/dev"
bind_mount /dev/pts "${IMAGE_ROOT}/dev/pts"
bind_mount /proc "${IMAGE_ROOT}/proc"
bind_mount /sys "${IMAGE_ROOT}/sys"
# Resolve DNS inside the chroot so apt works.
cp /etc/resolv.conf "${IMAGE_ROOT}/etc/resolv.conf" 2>/dev/null || true

echo "==> creating the ${PHRAME_USER} user and group"
in_image "groupadd --system ${PHRAME_GROUP} || true"
in_image "useradd --system --home /var/lib/phrame --gid ${PHRAME_GROUP} \
    --shell /usr/sbin/nologin ${PHRAME_USER} || true"
in_image "install -d -o ${PHRAME_USER} -g ${PHRAME_GROUP} -m 0750 \
    /var/lib/phrame /var/lib/phrame/log /var/lib/phrame/cache /opt/phrame"

echo "==> installing base packages"
in_image "dpkg --configure -a"
in_image "apt-get update"
# i2c-tools: i2cdetect for board diagnostics (I2C itself is enabled in the boot
# config.txt -- see deploy/image/README.md). fim: the resident display engine
# the shipped config uses (fim_display=1, run by phrame-fim.service) -- without
# it the frame has no display at all.
#
# Deliberately NOT here: the daemons' Python libraries (evdev, smbus, pyyaml,
# rpi-lgpio). Every phrame process -- engine, input, power, provisioning after
# the first boot, web UI -- runs from the production venv
# (/opt/phrame/venv/bin/python), whose dependencies deploy/device/setup.sh
# installs from deploy/device/requirements.txt on first boot. Installing those
# from apt as well is what made it unclear which copy a daemon actually used;
# one interpreter has one answer. python3-venv is here because building that
# venv needs it.
#
# The two exceptions are the things that must run before a venv exists:
#   * the bootstrap (phrame-bootstrap.sh, pure shell -- no Python packages);
#   * first-boot provisioning (python3-segno + python3-pil + the DejaVu fonts),
#     which raises the setup access point on a frame that has no network and so
#     cannot wait for the application to be installed. ADR 0005 records the
#     exception; the provisioning code's import list is pinned by
#     test/unit/test_provision_first_boot.py, so a change that reaches for a
#     venv-only dependency fails here rather than on a fresh frame.
# ansible-core is for the OS-config channel (ADR 0004, plan step 5): it has to
# be present for ansible-pull to run at all, and installing it here means an
# already-deployed frame does not need a re-image to get it.
# shellcheck disable=SC2086  # word-splitting is intended for the package list
in_image "DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3 python3-pip python3-venv i2c-tools git imagemagick fbi fim \
    python3-segno python3-pil fonts-dejavu-core ansible-core \
    curl ca-certificates unattended-upgrades cron locales minisign"
# minisign: the app update channel verifies each signed release on the frame
# (deploy/signing/verify.sh), so the verifier must be present on the device.

echo "==> setting locale, timezone and the watchdog"
in_image "sed -i 's/^#\s*${LOCALE//./\\.}/ ${LOCALE}/' /etc/locale.gen && locale-gen"
in_image "printf 'LANG=${LOCALE}\n' > /etc/default/locale"
in_image "timedatectl set-timezone ${TIMEZONE} || ln -sf /usr/share/zoneinfo/${TIMEZONE} /etc/localtime"
in_image "sed -i 's/^#\?RuntimeWatchdogSec=.*/RuntimeWatchdogSec=${WATCHDOG_SEC}/' /etc/systemd/system.conf"

# The application itself cannot be built inside this offline chroot (the venv
# needs the frame's own arch + piwheels), so the image ships a first-boot
# bootstrap instead: it pulls the pinned signed revision of the config repo,
# verifies it, builds the engine and installs it (deploy/device/
# phrame-bootstrap.sh), then disables itself. The frame converges on the same
# code path as an update, with no manual step beyond flashing + provisioning.
echo "==> installing the first-boot application bootstrap"
here="$(cd "$(dirname "$0")" && pwd)"
install -D -m 0755 "${here}/../device/phrame-bootstrap.sh" \
    "${IMAGE_ROOT}/usr/local/bin/phrame-bootstrap.sh"
install -D -m 0644 "${here}/../device/phrame-bootstrap.service" \
    "${IMAGE_ROOT}/etc/systemd/system/phrame-bootstrap.service"
# The frame's units are gathered under phrame.target, which is the default boot
# target: a frame booted into multi-user.target alone (the maintenance mode)
# does not run the frame. Install the target and make it the default by
# overriding default.target (which normally points at multi-user.target).
install -D -m 0644 "${here}/../device/phrame.target" \
    "${IMAGE_ROOT}/etc/systemd/system/phrame.target"
ln -sfn /etc/systemd/system/phrame.target \
    "${IMAGE_ROOT}/etc/systemd/system/default.target"
# enable the bootstrap the way sd_budget() enables the zram unit: a wants-symlink
# under phrame.target, which works in the offline chroot (no running systemd).
install -d "${IMAGE_ROOT}/etc/systemd/system/phrame.target.wants"
ln -sf ../phrame-bootstrap.service \
    "${IMAGE_ROOT}/etc/systemd/system/phrame.target.wants/phrame-bootstrap.service"

# First-boot Wi-Fi provisioning (ADR 0005), installed in the image so a
# factory-fresh frame raises its setup access point on the *first* boot: the
# bootstrap above needs a network, and this is what provides one. It cannot
# wait for the application, so it cannot wait for the venv either -- the unit
# runs deploy/device/phrame-provision.sh, which uses the system python until
# setup.sh has built the venv on a later boot.
echo "==> installing first-boot provisioning"
install -d "${IMAGE_ROOT}/opt/phrame/src"
cp -a "${here}/../../provision" "${IMAGE_ROOT}/opt/phrame/src/"
# A build host's bytecode cache must not end up in the image: it makes two
# builds of the same revision differ, and it is compiled by an interpreter the
# frame may not have.
find "${IMAGE_ROOT}/opt/phrame/src/provision" -name __pycache__ -type d -prune \
    -exec rm -rf {} +
install -D -m 0755 "${here}/../device/phrame-provision.sh" \
    "${IMAGE_ROOT}/usr/local/bin/phrame-provision.sh"
install -D -m 0644 "${here}/../../provision/phrame_provision/phrame-provision.service" \
    "${IMAGE_ROOT}/etc/systemd/system/phrame-provision.service"
ln -sf ../phrame-provision.service \
    "${IMAGE_ROOT}/etc/systemd/system/phrame.target.wants/phrame-provision.service"

run_tail

# The boot-partition half (user-data, network-config, the managed config.txt
# block) is prepare_boot.sh's job -- here we only did the rootfs. A full
# offline image preparation runs both via prepare.sh; the boot partition
# needs the caller's age identity, which this script deliberately does not
# touch (it runs as root, often inside a chroot).
echo "==> done (root filesystem); boot-partition files: run prepare_boot.sh or prepare.sh"
