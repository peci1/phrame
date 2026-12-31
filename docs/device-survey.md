# Device survey — the original phrame (192.168.1.205)

Read-only examination of the bench frame on 2026-12-25 (`pi@192.168.1.205`,
key installed via `ssh-copy-id` from this workstation). This document records
what actually runs on the device today, which plan assumptions it confirms,
and which nonstandard configuration is worth preserving into the new image
recipe and the migration playbook (stages 2 and 7).

## Hardware and OS — assumptions confirmed

| Plan assumption | Device reality |
|---|---|
| Raspberry Pi Zero W, ARMv6, 512 MB | Confirmed: Zero W Rev 1.1, BCM2835, `armv6l`, 432 MB usable, 100 MB swapfile |
| microSD ~15 GB, small fat32 boot + single ext4 root | Confirmed: 42 MB vfat `/boot` + 14.4 GB ext4 `/` (`noatime`), no second rootfs, no data partition |
| Original-era Debian | Confirmed: **Raspbian Stretch (Debian 9)**, kernel 4.19.66+ (Aug 2019 build), Python 3.5 |
| Touch-capable screen | Confirmed: **1024×600** panel forced via `hdmi_cvt 1024 600 60 6 0 0 0` (`hdmi_group=2`, `hdmi_mode=87`); framebuffer 1024×600@32. Note: the plan's `profile.yaml` example said 800×480 — the real panel is 1024×600 |
| Touch Phat | Confirmed: `touchphat` Python lib (0.0.1) installed, Pimoroni examples under `~/Pimoroni/touchphat/`, `touchphat-control.py` running |
| Power switch circuit | Confirmed: `poweroff_switch.py` running (GPIO17); the CircuitJS schematic is on the device at `~/apps/phrame/doc/circuit-20181221-0603.circuitjs.txt` |
| Health | `throttled=0x0`, 43.3 °C — PSU and thermals fine |

## What is deployed

- **App code:** `~/apps/phrame/` — a clone of `git@bitbucket.org:peci1/phrame.git`
  at commit **`f34ee45`** (2021-05-02, "Added apt update to update script").
  Working tree clean. That is **one commit behind `1599c54`** ("Enable writing
  to the photos folder over samba" — which only adds `update_scripts/35`,
  `chmod -R 777 /home/pi/photos`); the chmod was applied on the device by hand
  (visible in `.bash_history`), so the device state ≈ `f34ee45` + manual Samba
  changes. Both predate the abandoned `5954c37` refactor.
- **Home/dotfiles repo:** `~` itself is a clone of
  `git@bitbucket.org:peci1/phrame-home.git` (last commit 2017-12-26). It tracks
  the user systemd units, `.fimrc`, `.bashrc`/`.bash_aliases`, `.gitconfig`
  (`pi@phrame.cz`), `.ssh/authorized_keys` (device enrolment), `.local/bin/qr`
  and a vendored copy of the `qrcode` library for Python 3.5.
- **Runtime:** the whole stack runs as **user services via systemd linger**
  (`loginctl enable-linger pi`; `default.target` → `phrame.target`), not as
  root system services:
  - `fim.service` → `~/bin/run_fim_server.sh` →
    `fim -c 'while(1){popen "nc -l 127.0.0.1 9999";}' -T 1 -d /dev/fb0`
    (FIM 0.5~rc2 serves commands over a netcat socket on port 9999; `fbi`
    2.10 is also installed). `FBFONT=/usr/share/consolefonts/Lat2-VGA14.psf.gz`
    — a Czech-diacritics console font.
  - `slideshow.service` (Requires fim), `poweroff_switch.service`,
    `touchphat.service`, `touchscreen.service` — **both** input daemons run at
    the same time (touchphat busy-polls at ~7 % CPU); the new single profile
    driven input daemon replaces both.
  - All units `Restart=on-failure`; `getty@tty1` is disabled (no console
    login; SSH + user services only).
- **Updater:** the December-2017 generation (`updater.sh`,
  `updater-as-root.sh`, version 34, scripts 6…34). **It is not scheduled** —
  no cron entry, no systemd timer; the last real deploy was 2021-05-02.
  This device therefore no longer auto-updates at all.
- **Data:** `~/photos/` — 1 397 flat JPEGs (181 MB, mode 777), last touched
  2021-05-02. No event subfolders (the folder-derived event convention starts
  fresh with the new system). `~/mounts/samba_test/` and `~/.credentials/`
  exist but are empty — the Drive source and the mapped-mount idea were never
  completed on this device. The committed `datasources/client_secret.json`
  (434 B, 2017) **is present on the device** — rotate it (ADR 0011).

## Nonstandard configuration worth keeping

1. **MAC-derived hostname** — `rc.local` sets `phrame-<last 3 MAC bytes>`
   (here `phrame-fd44bf`) and a matching `/etc/hosts` entry. Keep in the image
   recipe: it is the fleet's addressing scheme today.
2. **Samba dropbox on the frame itself** — `smbd`/`nmbd`/`wsdd` all active;
   share `[fotky]` = `/home/pi/photos`, guest-ok, writable, 0777 masks, WINS
   support. The family actually used this to drop photos. Preserve the
   capability (as an opt-in role in the new ansible config, replacing the
   `chmod 777` with a dedicated `phrame-drop` user/group and a sane umask);
   it also proves the SMB direction works end to end.
3. **Boot/display config** — `hdmi_cvt 1024 600 60 6 0 0 0`,
   `hdmi_group=2`, `hdmi_mode=87`, `hdmi_drive=1`, `max_usb_current=1`,
   `dtparam=i2c_arm=on`, `consoleblank=0`, plymouth splash, `noatime` root,
   100 MB `dphys-swapfile`. Carry into `deploy/image/`.
4. **Wi-Fi credentials on disk** — `/etc/wpa_supplicant/wpa_supplicant.conf`
   (mtime 2017) holds three networks incl. the home network ("Peciho sit"),
   plaintext PSKs, `country=CZ`; `dhcpcd` starts wpa_supplicant per interface.
   Migration should carry or re-provision these; the new provisioning portal
   replaces this file with NetworkManager connections.
5. **Device enrolment via git** — `phrame-home` tracks
   `.ssh/authorized_keys`, so adding a key to the repo deployed SSH access.
   The new fleet story (deploy keys + signed artifacts) supersedes it, but the
   migration playbook must not lose existing keys.
6. **Package-drift detection** — `~/bin/newly_installed` diffs
   `aptitude search '~i !~M'` against `~/initial_install.log` (the 2017
   install manifest). A cheap ops trick worth keeping in `docs/operations.md`.
7. **Touch stack** — `Cap1xxx` (MPR121 over I2C), `evdev`, `pygobject`; no
   `/dev/input` event devices present while the panel touch is unplugged. The
   new input daemon must keep both backends (TPhat GPIO buttons, I2C/evdev
   touch) behind the device profile.
8. **Clock** — no RTC; at boot the clock came up at the last-saved time
   (April 2024) and was corrected by NTP afterwards. Ordering/caption code
   must tolerate clock skew before first sync (already an edge case in the
   plan).

## Corrections to plan assumptions

- Panel resolution is **1024×600**, not 800×480 (profile example).
- The device is at `f34ee45`, i.e. **before** `1599c54`; the "second last
  commit runs on the frames" estimate was one commit optimistic, but the
  delta is only the `chmod 777` script, applied manually anyway.
- The old updater is **inactive** on this device — migration step "stop and
  disable `periodic-updater`" may be a no-op here, but must still be verified
  per device (other frames may still have the timer).
- Both old OS repos are **Bitbucket** (`peci1/phrame`, `peci1/phrame-home`) —
  the migration playbook must repoint or retire both; `phrame-home` has no
  GitHub counterpart yet.