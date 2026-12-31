# Building a frame image

How to turn a blank microSD card into a bootable phrame frame. The goal is an
image that needs **no manual configuration beyond flashing and provisioning**:
the OS, packages, the unprivileged user, provisioning and the update machinery
are baked in, and a first-boot bootstrap installs the application itself (from a
signed revision of this repo) as soon as the frame has a network -- so a frame
can be posted to a family and left alone.

> **Status.** The recipe has been run for real: the current frame was built
> from a flashed image customised with `deploy/image/customise.sh` (plus the
> cloud-init setup the owner added), and it boots and shows photos. The
> remaining hardware-verified steps are marked *(hardware)*. The first signed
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

1. **Flash** Raspberry Pi OS Lite 32-bit to the microSD (Raspberry Pi Imager
   or `dd`). Do not customise through the Imager -- we do it deterministically.

2. **Mount** the root partition (and the boot partition, for step 4).

3. **Customise the root filesystem**:

   ```sh
   sudo deploy/image/customise.sh /mnt/phrame-root
   ```

   This chroots into the image to create the unprivileged `phrame` user,
   install the base packages (ImageMagick, fbi, fim, python3, minisign, ...),
   set the `cs_CZ.UTF-8` locale and timezone, point systemd at the hardware
   watchdog, and bake in the first-boot machinery: the bootstrap **and**
   provisioning (the tree, its unit, `deploy/device/phrame-provision.sh` and the
   `python3-segno`/`python3-pil`/`fonts-dejavu-core` packages it imports), plus
   the enabled units under `phrame.target`. See `deploy/image/customise.sh`.

4. **Configure the boot partition** *(hardware)*: edit the boot partition's
   `config.txt` to enable the panel, the watchdog and the I2C bus (the TPhat
   button board is a Cap1166 on I2C), e.g.

   ```
   dtparam=watchdog=on
   dtparam=i2c_arm=on
   dtoverlay=<panel-overlay>
   ```

   The exact panel overlay depends on the screen; confirm on the bench. The
   `python3-smbus` / `i2c-tools` packages and the vendored `touchphat`/`cap1xxx`
   libraries are installed by `customise.sh` / `setup.sh` (see
   `deploy/vendor/README.md`); the `dtparam=i2c_arm=on` line above is the one
   boot-partition piece they need.

5. **Generate the boot-partition files** -- never hand-edit them. With the
   frame in the fleet config (step 6) and the fleet secrets in place (the
   `phrame-fleet-config` README documents the one-time age setup):

   ```sh
   python3 deploy/image/generate_user_data.py <hostname> \
       --out-dir /mnt/phrame-boot
   ```

   [`deploy/image/generate_user_data.py`](../deploy/image/generate_user_data.py)
   builds `user-data` from `fleet.yml` + `devices/<hostname>.yml` (hostname,
   the owner's SSH keys, the sudoers drop-in, and the pinned release-signing
   public key `signing.minisign_pub` at `/etc/phrame/minisign.pub` -- the
   trust anchor `deploy/signing/verify.sh` prefers over the key shipped in
   this repo, see `docs/deploy.md`) and embeds the Drive
   service-account key decrypted from `secrets/drive_key.json.age` at
   `/var/lib/phrame/drive_key.json` (0600, owned by `phrame` -- the fleet
   config references it by this path, `sources.drive.key_file`). When the
   device file sets `wifi.ssid` it also emits `network-config` (the Wi-Fi,
   from `secrets/wifi-<ssid>.psk.age`) and a `wifi-psk` file for
   `/var/lib/phrame/wifi.psk`; without either, Wi-Fi comes from the
   first-boot provisioning portal instead. The decryption identity comes from
   `PHRAME_AGE_KEY` or the system keyring. Generation is what removes the
   failure class the old hand-edited template had: a parse error in a
   hand-written `user-data` makes cloud-init skip the *whole* file silently
   (no SSH key, no hostname, no per-device files, no error on the panel) --
   regenerate instead of editing.

   The input `profile.yaml` (copy `input/profile.example.yaml`) is the one
   per-device file left to copy on by hand, if the frame is not the default
   TPhat layout.

   The application itself is **not** seeded here: the image ships a first-boot
   bootstrap (below) that installs it, so there is no manual slot-seeding step.

6. **Add the frame to the fleet config** in the `phrame-fleet-config` repo
   (checked out gitignored at `deploy/fleet/`; see its README): copy
   `devices/phrame-fd44bf.yml` to `devices/<hostname>.yml`, set its `hostname`
   and Drive folders, commit. Step 5's generator needs this file, and the
   bootstrap/update applies it once the frame is up.

7. **Boot** *(hardware)*. On first boot:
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
   `phrame-fleet-config` repo), commit (step 6).
2. Image the card (steps 1-4) and generate the boot files onto the boot
   partition (step 5): `generate_user_data.py <hostname>` -- hostname, SSH
   keys, the pinned signing key, Drive key, optionally the Wi-Fi.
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
  `deploy/image/` (`partitions.txt`, `customise.sh`).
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