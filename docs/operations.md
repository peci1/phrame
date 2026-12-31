# Operating frames

Day-2 life of a phrame frame: what it reports, how to control it, and what to
do when something is wrong.

> **Status.** Everything below is implemented and deployed on the frame
> (RPi OS Lite Trixie, Zero W): engine + plugins + pre-convert cache, input,
> power, provisioning and the ordering hook (ADR 0014) are running; the
> unit-tested cores are covered by the 344-test suite. What remains
> hardware-verified by the owner: the live AP/portal provisioning test
> (`phrame-provision --force-ap`) and the physical button/power tests.

## What a frame reports

- **Health endpoint** (LAN): engine up, index readable, last render produced,
  display alive, disk not critical. This is also the post-update heartbeat that
  commits an application update (ADR 0004).
- **Web UI** (LAN): slideshow control (play/pause/next/prev), source
  management, Wi-Fi management, device health. A QR for the UI is shown on a
  button press (FR-11).
- **Logs**: volatile — journald in RAM (`Storage=volatile`, capped at 32 MB),
  no engine log file (ADR 0018). Logs do **not** survive a reboot; for a
  post-mortem, temporarily set `Storage=auto` in
  `/etc/systemd/journald.conf.d/50-phrame-volatile.conf` and restart journald.
- **Notifications**: offline, disk pressure, high temperature, failed update,
  new version (the engine's notification/webhook hooks).

## Everyday control

| Want | How |
|---|---|
| Add a photo source | Web UI -> sources -> add a Google Drive folder or a NAS share (FR-1) |
| Change Wi-Fi | Web UI -> network (after provisioning; the AP portal is first-boot only) |
| Skip to the next/previous photo | Panel buttons or taps, per `input/profile.yaml` (FR-11) |
| Show the web-UI QR | Long-press the bound button (profile `qr` action) |
| Turn the frame off | The power switch (graceful shutdown, FR-12) |

## First-boot provisioning

A frame with no Wi-Fi configured provisions itself from its own panel
(FR-10, ADR 0005), with no keyboard and no monitor:

1. `phrame-provision.service` (oneshot, root, ordered before the engine) waits
   a bounded time at boot for NetworkManager to associate. If a network comes
   up, it hands over to the engine immediately and the unit disables itself.
2. Otherwise it raises the `phrame-setup` access point (NetworkManager shared
   mode: WPA2 + DHCP + DNS at 10.42.0.1), shows a QR on the panel carrying a
   **WiFi setup code** (scanning it joins the phone to the AP; the SSID and a
   per-run password are also drawn as text, so the AP can be joined by hand),
   and serves the captive portal on the AP -- every unknown path redirects to
   the form, so iOS/Android captive-portal checks open it by themselves.
3. The owner submits the home Wi-Fi; the frame connects, tears the AP down and
   shows the web-UI QR (with the engine's port) on the panel. A failed attempt
   re-raises the AP with the same credentials so the owner can retry; the
   failure message reaches the phone's polling page.
4. If the owner never submits, the portal wait times out (10 min per visit),
   the AP is torn down and the engine takes the panel over; the unit stays
   enabled and retries on the next boot.

After provisioning the unit is **disabled** -- Wi-Fi changes go through the
engine's web UI, so there is no standing root service. To test the AP flow on
an already-provisioned frame (it will drop its network for the duration; you
must be near it to re-power it afterwards), run the module directly with
`--force-ap`, which skips the network check and raises the AP anyway:

```sh
sudo /opt/phrame/venv/bin/python -m provision.phrame_provision --force-ap
```

Submitting the frame's *current* Wi-Fi credentials through the portal brings
the network (and SSH) back; otherwise power-cycle it.

## When something is wrong

**Frame offline / not updating.**
- It is off most of the time; updates land on the next boot (the ansible-pull
  timer is `Persistent`). Check it is powered and on the network.
- `systemctl status ansible-pull-phrame.timer` and the last pull's logs; a
  signature verification failure means the config revision is untrusted --
  check `deploy/signing` (the fleet key must be provisioned).

**A photo source shows nothing.**
- Drive: the folder must be shared with the service-account address; a 403 or
  an empty result usually means it was un-shared (ADR 0011).
- NAS/SMB: the share is mounted on demand (automount). If the NAS was off, the
  mount happens on first access; the engine keeps showing cached renders until
  then and restores the photos once the share is back (FR-3 degraded mode).

**The slideshow stopped or looks frozen.**
- The hardware watchdog reboots a genuinely hung frame within
  `RuntimeWatchdogSec`. If it is merely paused, that is the visible
  pause-and-resume state (FR-9), not a fault.

**An update failed.**
- The frame rolls back to the previous version *and* settings automatically and
  records the failed release (skipped on later attempts). The failure shows in
  the web UI. Releasing a fix and bumping `phrame_config_version` / the app
  version recovers the frame.

**Power / shutdown issues.**
- The power switch requires a sustained hold (debounce + hold threshold) so a
  glitch cannot halt the frame; shutdown goes through `systemctl poweroff` via
  a narrow sudoers rule, never as root (FR-12). A `~/.nopoweroff` file blocks
  shutdown for maintenance.

## SD-card write budget

The card is the frame's most wear-prone part, so writes are budgeted
(**ADR 0018**): only photo download/convert, photo-db updates and OS/app
updates write on a recurring basis. Concretely: the engine writes no log file
(`log_files=` empty), journald is volatile, rsyslog is not used, swap is zram
(never the SD card), and the display files are hard links into the pre-convert
cache (a photo change links, it does not write). The ordering window is a RAM
file (`/dev/shm/phrame-ordering.json`): it crosses the per-photo-change process
boundary and survives service restarts, but never touches the card and resets
at reboot (ADR 0018).

- Steady state (no cache refill, no updates) the card is essentially idle:
  small `photos.db` transactions per photo change and a batched stats write
  every 5 minutes (bounded; `show_stats=0` disables it entirely).
- During a cache fill or reconversion the card works hard by design; the
  quota bounds the total.
- Check the budget holds: `swapon --show` should list `/dev/zram0` only; there
  should be no `/var/log/journal`; `deploy/device/sd-hardening.sh` (idempotent)
  re-applies everything if a device drifts.

## Maintenance access

- SSH is per-device (key placed at imaging time); there is no shared password.
- The `phrame` service user is unprivileged; its only root capability is
  `systemctl poweroff` (`deploy/ansible/roles/users`).
- For a hung frame that the watchdog did not catch, power-cycle it; on resume it
  remounts sources, sweeps the render cache and resumes the slideshow. The
  ordering window is a RAM file, so after a reboot the first photo change draws
  a fresh batch (accepted trade-off, ADR 0018) -- everything else resumes as
  before (FR-12).