# Hardware checklist

Everything on this list needs a person at the frame: a finger on a button, an
eye on the panel, or a hand on the power switch. None of it can be verified
remotely, and none of it blocks the software — but each item is the only proof
that a piece of the product actually works on the real device.

Work through it after any change that touches the display, the input daemons,
the power path, provisioning or the image. Tick the box, note the date and the
release, and record anything that differs from "what good looks like".

## 1. The panel

- [ ] **A photo fills the panel** — 1024×600, no letterbox unless the photo's
      own aspect needs one, and the letterbox is **black** (not white).
- [ ] **The caption is legible** — event on the left, date on the right, in the
      top stripe; Czech diacritics render correctly (`ř`, `š`, `ě`, `ž`), and a
      long event is truncated rather than overflowing.
- [ ] **Nothing is drawn over the photo** — no status bar, no login prompt, no
      blinking cursor in a corner. (The kernel console has to stay on `tty1`
      for this board to boot at all; ADR 0022 records why, and fim's `-q` is
      what keeps the panel clean.)
- [ ] **A photo change is quick** — roughly a second, not tens of seconds. A
      switch that hits the pre-convert cache does no image work at all.

## 2. The buttons (TPhat)

Press and **release** — the board reports on release.

| Key | Action | What good looks like |
|---|---|---|
| Enter | next | the panel changes; the status bar says `Další` |
| Back | previous | the panel changes back; `Předchozí` |
| A | play/pause | freezes and resumes; `Pauza` / `Přehrávání` |
| B | slide interval | the next change comes sooner or later; `Interval: X` |
| C | random / chronological | `Náhodně` / `Chronologicky` |
| D | QR / Wi-Fi | connected: a QR of the phone UI, and a second press returns to the photo. Offline: the setup access point comes up |

- [ ] Every press is logged (`input: <key> -> <action>`) and every popup
      appears **before** the engine answers, not seconds after.
- [ ] A press while a change is in flight is refused with a "frame busy" and
      the next press works — the frame does not lock up.

## 3. The touchscreen

- [ ] Tapping the left/right zones moves the slideshow, the same as the keys.
- [ ] Unplugging the USB cable and replugging it recovers without a reboot
      (the daemon retries when its device disappears).

## 4. The power switch

- [ ] **A deliberate flip shuts the frame down gracefully** — services stop,
      the filesystem is synced, the panel goes dark. No corruption on the next
      boot.
- [ ] **A short glitch does nothing** — the debounce and the hold threshold
      tell a flip apart from a brownout.
- [ ] `sudo touch /home/phrame/.nopoweroff` blocks a shutdown (the maintenance
      hatch); removing the file re-arms it.

## 5. Provisioning — the first-boot path

This is the one that has never been exercised on a factory-fresh frame, and
the one a new owner depends on most.

- [ ] **A frame with no Wi-Fi raises `phrame-setup` on its first boot** and
      shows a QR on the panel. It used to come up on the *second* boot, because
      the provisioning unit did not exist yet when the bootstrap that installs
      it ran; shipping it in the image is what fixes that (ADR 0005's
      amendment).
- [ ] Joining that AP from a phone opens the captive portal; submitting a
      WPA2 network connects the frame, drops the AP and starts the slideshow.
- [ ] **A wrong passphrase fails visibly and the AP comes back** so the owner
      can retry — the frame is never left dark and unreachable.
- [ ] The AP presents as **plain WPA2**. An older client that trusts a WPA3
      advertisement and tries SAE cannot join it; ADR 0005 records why PMF is
      disabled.

## 6. The SD card

The card is the component that has already failed once on this project.

- [ ] Use a **branded high-endurance** microSD (SanDisk High/Max Endurance,
      Samsung PRO Endurance). A card that cannot negotiate high-speed mode, or
      that reads at a fraction of its rating, is on its way out.
- [ ] After a week: `sudo vcgencmd get_throttled` reports `throttled=0x0`, and
      the boot is not pathologically slow.
- [ ] The journal stays in RAM (ADR 0018) — `journalctl --disk-usage` shows no
      persistent directory, and the card's write count grows only with photo
      conversions and updates.

## 7. After an update

- [ ] The frame comes back on the new release and shows photos within a couple
      of minutes.
- [ ] `phrame-update`'s health gate passed (no rollback, nothing blacklisted):
      the release marker names the version it moved to.
- [ ] A caption or panel change that invalidates the pre-convert cache is
      reconverting, and the frame is still showing photos while it does.

## Recording the result

Add a line to this table rather than editing the boxes above, so the history of
what was tested stays visible:

| Date | Release | Frame | Result | Notes |
|---|---|---|---|---|
| 2026-12-29 | hand-built, schema 7 | phrame-fd44bf | panel, buttons, power, web UI verified over SSH | the live AP test and the factory-fresh first boot are still outstanding |
| 2026-12-30 | hand-built | phrame-fd44bf | touchscreen ✓, TPhat short presses ✓, deliberate power-switch operation ✓ | the long-press Wi-Fi key (C held) did nothing: the press handler was never registered (the library exposes `on_touch`, the daemon looked for `on_press`), so every hold read 0.0 and the long-press binding never fired — fixed and deployed, re-test pending. A quick power flip stays untestable on this frame: re-powering shorts the Pi's RUN pin and resets it |