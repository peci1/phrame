# microSD image recipe

How to turn a blank microSD card into a bootable phrame frame. The result is a
**complete-on-first-boot** image: engine, plugins, daemons, units, provisioning
and the update agent are all present before the device ever joins a network
(ADR 0003, ADR 0004).

This is hardware/build-host territory -- the exact package versions, the
watchdog overlay and the first-boot handover are **verified on the bench Pi**
(see `docs/build-image.md` for the walkthrough and the BFU checklist).

## Base

Raspberry Pi OS **Lite 32-bit, Trixie** -- the chosen base (ADR 0003, amended
2026-12-26) -- with the Zero W Cypress Wi-Fi firmware pin and the offending
package held. It is the only mainstream distro family with first-class ARMv6
support for the Zero W.

## Partition layout

See `partitions.txt`: the legacy 43 MiB fat32 boot + a single ext4 root is kept
for phase 1. Application-level A/B (the engine updater) does not need a dual
rootfs (ADR 0010).

## Build steps (summary)

1. Flash Raspberry Pi OS Lite 32-bit to the microSD.
2. Mount the root partition and run `customise.sh <mount> [hostname]`, which
   chroots into the image to:
   - create the unprivileged `phrame` user,
   - install the base packages (ImageMagick, fbi, python3, ...),
   - enable the hardware watchdog overlay + systemd runtime watchdog,
   - apply the SD-card write budget (ADR 0018: volatile journald, zram swap,
     no on-card swapfile),
   - trim the units a frame does not need (cloud-init, rpi-resize-swap-file,
     rfkill, bluetooth, alsa; `NetworkManager-wait-online` disabled, avahi
     kept), mask the rpi-swap generator's zram-writeback units (they fail once
     `rpi-resize-swap-file` is masked, and there is no on-card swapfile to
     write back to anyway) and set the hostname.
   The trim/hostname/SD steps are also runnable on their own:
   `customise.sh --tail <mount> [hostname]` (an already-customised image) and
   `customise.sh --live [hostname]` (a running frame -- this is how the bench
   device was brought to the same state without a reflash).
   The boot partition's `config.txt` is edited around this (the panel overlay,
   `dtparam=watchdog=on`, and `dtparam=i2c_arm=on` for the TPhat button board --
   a Cap1166 on I2C; the `touchphat`/`cap1xxx` libraries it needs are vendored
   in `deploy/vendor/`) -- see `docs/build-image.md` step 4.
3. Seed the application slot (`/opt/phrame/current`) from a signed release
   artifact -- the engine + plugins + the patch series (the engine updater
   maintains it afterwards; ADR 0004).
4. Generate the boot-partition files with
   `generate_user_data.py <hostname>` -- hostname, SSH keys and the Drive key
   come from the `phrame-fleet-config` repo (`fleet.yml` +
   `devices/<hostname>.yml` + the age-encrypted `secrets/`); see
   `docs/build-image.md` and the fleet repo's README. The input
   `profile.yaml` is copied on by hand when the frame is not the default
   TPhat layout.
5. First boot: provisioning takes over if no Wi-Fi is configured (QR + captive
   portal); otherwise the engine starts. See `docs/deploy.md`.

> `customise.sh` is a build-host script; run it where the image can be chrooted
> (a Pi, or an arm host with qemu-user for foreign architectures). It is
> shellcheck-clean but its effects are confirmed on the hardware.

## Seed leftovers on the boot partition

An image customised for first-boot seeding may carry `user-data` /
`network-config` (cloud-init) and `userconf.txt` (RPi OS `userconfig.service`)
on the boot partition. The trim masks cloud-init, so those files are inert
after the first boot; they are left in place (harmless, and the masking is
reversible). `userconfig.service`/`rpi-resize.service` are one-shot first-boot
units: already spent on a flashed card, and not needed on a reflash because
`customise.sh` creates the user and the host workflow resizes the image before
flashing.