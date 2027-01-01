# Building a frame image

How to turn a blank microSD card into a bootable phrame frame. The goal is an
image that needs **no manual configuration beyond flashing and provisioning**:
the OS, packages, the unprivileged user, provisioning and the update machinery
are baked in, and a first-boot bootstrap installs the application itself (from a
signed revision of this repo) as soon as the frame has a network -- so a frame
can be posted to a family and left alone.

> **Status.** The recipe has been run for real: the current frame was built
> from a flashed image customised with the image recipe in `deploy/image/`
> (plus the cloud-init setup the owner added), and it boots and shows photos.
> The remaining hardware-verified steps are marked *(hardware)*. The first signed
> release, `v1.0.0`, predates the branch consolidation; releases are tagged on
> `main` (see Reproducibility notes).

## What you need

- A Raspberry Pi **Zero W** (ARMv6, 512 MB), a touch panel, the TPhat-style
  button board and the graceful-shutdown power circuit.
- A microSD card (16 GB or more).
- A build host that can chroot into an ARM image -- a Raspberry Pi, or an
  arm64 host with `qemu-user-static` + `binfmt-support` for foreign
  architectures.
- Raspberry Pi OS **Lite 32-bit, Trixie** — the chosen base (ADR 0003,
  amended 2026-12-26), with the Zero W Cypress Wi-Fi firmware pin and the
  offending package held; Bookworm remains the fallback if the pin proves
  fragile on hardware.

## Steps

1. **Download** the Raspberry Pi OS Lite 32-bit image from the Raspberry Pi
   site. Do not customise through Raspberry Pi Imager -- we do it
   deterministically with `prepare.sh` below.

   The vocabulary of the whole flow: **prepare** happens here, on the build
   host; the image is **flashed**; **provisioning** (the Wi-Fi portal) happens
   on the frame's first boot.

2. **Customise the image file** (the recommended path; if you skip it,
   customise the flashed card in step 4 instead):

   Needs the frame in the fleet config (step 5) and an age identity for the
   fleet secrets (the `phrame-fleet-config` README documents the one-time
   setup). Loop-mount the image in the layout the build expects: the rootfs at
   `/mnt/phrame-root`, and the boot partition nested at
   `/mnt/phrame-root/boot/firmware` -- its mount point on the device (see
   `deploy/image/partitions.txt`). The nested boot mount is what makes the
   default boot directory (`<root>/boot/firmware`) work and puts the
   generated `config.txt` block on the real boot partition.
   (p1 is the fat32 boot partition, p2 the ext4 rootfs):

   ```sh
   IMG=<raspios-lite image>.img
   LOOP=$(sudo losetup --find --partscan --show "$IMG")
   sudo mkdir -p /mnt/phrame-root/boot/firmware
   sudo mount "${LOOP}p2" /mnt/phrame-root
   sudo mount "${LOOP}p1" /mnt/phrame-root/boot/firmware
   ```

   One command customises the root filesystem *and* generates the
   boot-partition files -- the whole card is prepared before flashing. Run
   it as yourself, no `sudo`: the scripts elevate internally only where root
   is actually required (the chroot work), which keeps your session -- and
   its keyring -- alive for the boot half:

   ```sh
   deploy/image/prepare.sh /mnt/phrame-root <hostname>
   ```

   (Headless or CI builds without a keyring can still pass the identity
   explicitly: `PHRAME_AGE_KEY=~/.config/phrame/fleet.agekey
   deploy/image/prepare.sh ...`.)

   The chroot work creates the unprivileged `phrame` user,
   installs the base packages (ImageMagick, fbi, fim, python3, minisign, ...),
   sets the `cs_CZ.UTF-8` locale and timezone, points systemd at the hardware
   watchdog, and bakes in the first-boot machinery: the bootstrap **and**
   provisioning (the tree, its unit, `deploy/device/phrame-provision.sh` and the
   `python3-segno`/`python3-pil`/`fonts-dejavu-core` packages it imports), plus
   the enabled units under `phrame.target`. See
   `deploy/image/prepare_rootfs.sh`.

   `prepare.sh` is the orchestrator: it runs the rootfs half
   ([`prepare_rootfs.sh`](../deploy/image/prepare_rootfs.sh)) and then the
   boot half ([`prepare_boot.sh`](../deploy/image/prepare_boot.sh), wrapping
   [`prepare_boot.py`](../deploy/image/prepare_boot.py)) -- never
   hand-edit the generated files. The boot half writes into the boot
   partition at `/mnt/phrame-root/boot/firmware` (override with
   `PHRAME_BOOT_DIR` when the boot partition is mounted separately); it can
   also be run on its own (`prepare_boot.sh <root> <hostname>`, or
   `prepare.sh --boot-only`) when the boot partition was prepared separately.
   It refuses to run when that directory holds no stock `config.txt` -- that
   means the boot partition is not mounted there, and it will not create a
   config.txt containing only the generated block.
   The trim modes stay rootfs-only: `prepare.sh --tail <root> [hostname]`
   (an already-customised image) and `prepare.sh --live [hostname]` (a
   running frame) never touch the boot partition.
   Privileges are handled per half: `prepare_rootfs.sh` elevates itself with
   `sudo` when it is not run as root, while the boot half stays in your
   session -- it generates into a temporary (tmpfs) staging directory and
   only the final copy into the boot partition is elevated, and then only
   when the partition is not writable by you. That is what keeps the
   keyring lookup working: `sudo` would strip the session keyring, so the
   scripts never wrap the whole run in `sudo`.

   The generator builds `user-data` from `fleet.yml` +
   `devices/<hostname>.yml` (hostname, the owner's SSH keys, the sudoers
   drop-in, and the pinned release-signing public key `signing.minisign_pub`
   at `/etc/phrame/minisign.pub` -- the trust anchor `deploy/signing/verify.sh`
   prefers over the key shipped in this repo, see `docs/deploy.md`) and embeds
   the Drive service-account key decrypted from `secrets/drive_key.json.age` at
   `/var/lib/phrame/drive_key.json` (0600, owned by `phrame` -- the fleet
   config references it by this path, `sources.drive.key_file`). When the
   device file sets `wifi.ssid` it also emits `network-config` (the Wi-Fi,
   from `secrets/wifi-<ssid>.psk.age`) -- a first-boot-only artifact: the
   signed update channel never touches Wi-Fi, so changing the network
   afterwards means re-imaging (or SSH in and set it by hand). Without a
   configured network, Wi-Fi comes from the first-boot provisioning portal
   instead. It also manages `config.txt`: the
   merged `boot:` section of the fleet config (the firmware watchdog overlay,
   `dtparam=i2c_arm=on` for the TPhat button board -- a Cap1166 on I2C whose
   vendored libraries `prepare_rootfs.sh` / `setup.sh` install, see
   `deploy/vendor/README.md` -- and the panel/display timing) becomes a
   generated, marker-delimited block in the file's general section (before
   the first `[all]`/`[pi4]`-style section header, so the lines are not
   scoped to one model), replacing the hand-edited boot-partition step
   entirely; everything outside the block is the image's own config. The
   exact panel settings were confirmed on the
   bench; a frame with different hardware overrides individual keys under its
   device file's `boot:` block. The decryption identity comes from
   `PHRAME_AGE_KEY` or the system keyring. Generation is what removes the
   failure class the old hand-edited template had: a parse error in a
   hand-written `user-data` makes cloud-init skip the *whole* file silently
   (no SSH key, no hostname, no per-device files, no error on the panel) --
   regenerate instead of editing. Run `deploy/image/prepare_boot.sh
   <image-root> <hostname>` (or the Python engine it wraps) directly only when
   the boot partition was prepared separately.

   The input `profile.yaml` (copy `input/profile.example.yaml`) is the one
   per-device file left to copy on by hand, if the frame is not the default
   TPhat layout. The application itself is **not** seeded: the image ships a
   first-boot bootstrap (step 6) that installs it, so there is no manual
   slot-seeding step.

   When the image is done, unmount innermost first and release the loop
   device:

   ```sh
   sudo umount /mnt/phrame-root/boot/firmware /mnt/phrame-root
   sudo losetup -d "$LOOP"
   ```

3. **Flash** the image to the microSD (Raspberry Pi Imager or `dd`): the
   customised image from step 2, or the plain download if step 2 was skipped
   (then do step 4 before the card goes into the frame):

   ```sh
   sudo dd if=<image>.img of=/dev/mmcblkX bs=4M status=progress conv=fsync
   ```

4. **Customise the flashed card** -- only if step 2 was skipped. Insert the
   card in a reader and mount it in the same layout as step 2: rootfs
   partition at `/mnt/phrame-root`, boot partition nested at
   `/mnt/phrame-root/boot/firmware`. The kernel scans the card's partitions on
   insertion, so there is no `losetup` step (`/dev/sdb2` and `/dev/sdb1` for
   `/dev/sdb`):

   ```sh
   sudo mkdir -p /mnt/phrame-root
   sudo mount /dev/sdb2 /mnt/phrame-root
   sudo mount /dev/sdb1 /mnt/phrame-root/boot/firmware
   ```

   Then run the same command as step 2 (`prepare.sh /mnt/phrame-root
   <hostname>`, as yourself -- no `sudo`). When the card is done, unmount
   innermost first (no loop device to release):

   ```sh
   sudo umount /mnt/phrame-root/boot/firmware /mnt/phrame-root
   ```

5. **Add the frame to the fleet config** in the `phrame-fleet-config` repo
   (checked out gitignored at `deploy/fleet/`; see its README): copy
   `devices/phrame-fd44bf.yml` to `devices/<hostname>.yml`, set its `hostname`
   and Drive folders, commit. Steps 2/4's generator needs this file, and the
   bootstrap/update applies it once the frame is up.

6. **Boot** *(hardware)*. On first boot:
   - if no Wi-Fi is configured, **provisioning** takes over **on this first
     boot** — it is in the image and runs on the system python, because the
     venv it uses on an installed frame does not exist yet (ADR 0005): the
     frame raises the `phrame-setup` access point, shows a QR on the panel
     carrying a WiFi setup code (scanning it joins the phone to the AP; the
     SSID and password are also drawn as text) and serves the captive portal
     for the owner to submit credentials (FR-10);
   - the **bootstrap** (`phrame-bootstrap.service`, baked into the image) then
     pulls the pinned signed revision of this repo, verifies it, builds the
     engine and installs it, applies the fleet config, and disables itself. The
     frame converges on the same code path as an update -- no manual step beyond
     flashing, provisioning and the per-device files above;
   - from then on `phrame-update.timer` keeps the application and the fleet
     config current, unattended.

## BFU checklist

The intended zero-training flow for a new frame:

1. Add the frame to the fleet config (`devices/<hostname>.yml` in the
   `phrame-fleet-config` repo), commit (step 5).
2. Prepare the image (steps 1-2): download the base image, loop-mount it and
   run one command that does root and boot together (as yourself, no `sudo`;
   the scripts elevate internally where root is needed):
   `prepare.sh <root> <hostname>` -- hostname,
   SSH keys, the pinned signing key, Drive key, optionally the Wi-Fi, and the
   managed `config.txt` block (watchdog, I2C, panel timing). Then flash
   (step 3). If you flashed before customising, run the same command on the
   card instead (step 4).
3. Power on.
4. On the panel: a QR code + captive portal appears (if no Wi-Fi yet).
5. From a phone: join the frame's AP, fill in the home Wi-Fi.
6. The bootstrap installs the application and applies the fleet config (sources,
   hostname) on its own; the panel shows the welcome screen until the first
   photo is ready.
7. (Optional) From the LAN web UI: add more Drive folders / a NAS share, or set
   the device profile (display size, button/touch layout).
8. Confirm the health heartbeat (the web UI shows the frame online).
9. Leave it. It updates itself -- application and fleet config -- unattended
   from then on.

No keyboard, no monitor beyond the panel, no terminal.

## Reproducibility notes

- The base OS, package list and partition layout are pinned in
  `deploy/image/` (`partitions.txt`, `prepare_rootfs.sh`).
- The application is a signed, versioned artifact (`deploy/signing/`), so a
  frame runs a known engine + plugin combination. The first release,
  **`v1.0.0`** (a tag predating the consolidation onto `main`) is pinned by
  `MANIFEST.json` + `MANIFEST.minisig` in the repo root;
  `deploy/signing/verify.sh` checks any release against the fleet public key.
- Frames pull updates themselves: `phrame-update.timer` fetches the pinned
  signed revision of this repo, verifies it, rebuilds the engine from that exact
  revision and A/B-swaps it behind a health gate (`deploy/device/
  phrame-update.sh`). A first-boot `phrame-bootstrap.service` (baked into the
  image) runs the same path once to install the application.
- Per-frame identity, Wi-Fi and centrally managed sources live in the
  `phrame-fleet-config` repo, checked out gitignored at `deploy/fleet/`
  (see `docs/deploy.md` and the fleet repo's README); secrets (the Drive key,
  a Wi-Fi passphrase) are age-encrypted blobs in that repo's `secrets/`,
  decrypted only on the build host at imaging time and placed on the device
  by the generated `user-data` -- plaintext never enters any repo.
- Everything a device needs lives in this repo (plus the `phrame-fleet-config`
  repo); a third party can rebuild a frame end to end (FR-14).