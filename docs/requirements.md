# Requirements

Reviving `phrame` from an abandoned hobby script into an open-source,
self-updating digital photo frame that can be built and deployed by anyone.

## Goals

A fresh microSD is imaged, the device provisions its Wi-Fi from its own panel
via QR + captive portal, the owner adds Google Drive folders and a NAS share
from a phone, photos appear pre-rendered at panel resolution with date and
event burned in, shown in event-batched runs — and the frame updates itself
unattended for months while surviving arbitrary power cuts.

## Scope

### In

- Engine: ePiframe fork pinned to an upstream tag, kept close to upstream via
  a small rebasable patch series (ADR 0002).
- Sources: **Google Drive shared folders** and **NAS SMB/CIFS shares**, any
  number of each, merged into one pool — no profile switching (ADR 0001).
- Preprocessing: EXIF date (primary), event name from the subfolder
  structure, caption burn-in, orientation, resize/crop to the exact panel
  resolution, on-device cache with size quota and LRU eviction.
- Ordering: **event-batched runs by default** (5–10 photos per event,
  time-ordered within the event, events drawn recency-weighted with novelty
  suppression), plus a deterministic recent window for prev/next (ADR 0013).
- Provisioning: no Wi-Fi → access point + QR code + captive portal → connect
  → fall back to AP on failure; QR for the LAN web UI on a button press
  (ADR 0005).
- Device shell: one input daemon with a device profile (TPhat buttons vs
  touchscreen), power-switch daemon with debounce and graceful shutdown,
  hardware watchdog, clean boot resume.
- Deployment: Raspberry Pi OS Lite 32-bit (ADR 0003), reproducible image
  recipe, ansible-managed OS/config (ADR 0004, amended by ADR 0023: the
  updater runs the playbook), signed releases, app-level A/B updates with
  heartbeat and automatic rollback (ADR 0010), fleet migration path (ADR 0012).
- Open source: documented, reproducible build so a third party can run their
  own frames (ADR 0009).

### Out

- **Google Photos as a source.** Google removed the `photoslibrary*` read
  scopes on 31 March 2025; shared albums were removed and the replacement
  Picker API is client-side per-photo. Scraping the undocumented
  shared-album endpoint was explicitly not chosen.
- Self-hosted hub (Immich / nextCloud Photos) — not selected; the source
  interface leaves room for it later.
- miniDLNA/UPnP browsing — the SMB share covers the NAS case.
- Snap/app-store distribution and any commercial store channel.
- 64-bit-only or armv7+ platforms and atomic distros that need them
  (Ubuntu Core, Fedora IoT, openSUSE MicroOS, balenaOS) — incompatible with
  the Zero W's ARMv6.
- Replacing the display engine (fbi/FIM stays, ADR 0006) or the enclosure
  mechanics (existing `box/*.stl`, `box/phrame.blend`).
- Public Google OAuth app verification — deferred; the service-account model
  needs none (ADR 0011).

## Functional requirements

| # | Requirement | Acceptance criterion |
|---|---|---|
| FR-1 | Add/remove cloud and NAS folders from the LAN web UI or REST API | A folder added from a phone appears and is displayable within one sync interval, no device interaction |
| FR-2 | Multiple Drive folders and SMB shares shown as one pool | Photos from all enabled sources interleave; a duplicate in two folders is shown once |
| FR-3 | Background incremental sync | Adding 100 photos needs no restart; a sync failure keeps the last good index and retries with backoff |
| FR-4 | Photos pre-rendered before display | Nothing shown until a panel-resolution render exists; the conversion status (converted / not-yet-converted / failed, with the reason) is recorded in the index (ADR 0017) — a photo change never triggers a conversion, only converted photos are picked; a failed photo is not retried until its file changes, and is skipped without stalling |
| FR-5 | Caption from EXIF date + folder-derived event name | e.g. `12. 7. 2026 · Prague · Wedding`; missing EXIF falls back to mtime / Drive `createdTime`; missing event → no event text. The photo keeps its full size and the caption rides a translucent black stripe over it — event left, date right; a portrait photo instead has the event's levels one per line over the photo, with the date top-right in both cases (ADR 0022) |
| FR-6 | Cache bounded by configurable quota | Quota never exceeded; least-recently-shown evicted first; renders written atomically |
| FR-7 | **Default ordering is event batching** (ADR 0013) | Consecutive photos come from one event, run length 5–10 (or the whole event if smaller; runs never wrap, so the closing run of a large event may be shorter), sorted by `taken_at`; events drawn recency-weighted; an event shown in the last N batches is suppressed; on a synthetic library, recent events appear markedly more often and no event is starved forever |
| FR-8 | prev/next deterministic over recent window | 30 prevs after 30 advances return to the start photo; `next` walks within the current run and draws a new batch when exhausted; the window is deterministic across photo changes and lives in the service process, so it costs the SD card nothing — and it resets when the service or the machine restarts, which is accepted (ADR 0018) |
| FR-9 | Manual navigation does not silently stop playback | next/prev keep dwell-timer semantics explicit (pause-and-resume is a visible state) |
| FR-10 | First-boot provisioning without a keyboard | No Wi-Fi → AP + QR + captive portal → connect → engine starts; failure → back to AP |
| FR-11 | LAN web UI reachable and controllable | A simplified Czech phone UI (its own service, port 8081): the current photo, play/pause/next/prev, the slide interval, Wi-Fi (status, saved networks, scan, connect) and sources (add/remove Drive folders and NAS shares, browse the indexed events, play one). A QR of its address on a button press; the engine's own admin UI stays available for administration |
| FR-12 | Graceful power-off and resume | Power switch → clean shutdown; on power restoration the slideshow resumes from the converted pool (the prev/next window resets with the machine — ADR 0018) |
| FR-13 | Unattended updates with rollback | Installs without user action, verified, commits only after a health heartbeat, reverts version *and* settings on failure |
| FR-14 | Reproducible third-party build | A documented sequence produces a working frame from a blank microSD |

## Non-functional requirements

- **Hardware budget:** Zero W — ARMv6, 512 MB RAM, single core ~1 GHz,
  microSD. One render worker; explicit ImageMagick memory/map limits; no
  Chromium-class kiosk.
- **Responsiveness:** boot to first photo < ~90 s cold; a ready render on
  screen < ~1 s; UI interactions < ~300 ms.
- **Storage/wear:** all state on the microSD; `noatime`, WAL-mode SQLite,
  rotated logs, atomic writes with `fsync`; configurable render-cache quota
  (few hundred kB per photo).
- **Robustness:** every external dependency optional at runtime; failures
  degrade to "show what is already rendered", never crash-loop.
- **Security:** no secrets in the repo (the committed
  `datasources/client_secret.json` is removed and must be **rotated** — it
  stays in history); unprivileged services with narrow sudoers;
  signature-verified updates and config repo; LAN-only web UI with
  token/API-key auth.
- **Observability:** structured logs, a health endpoint, notifications for
  offline, disk pressure, high temperature, failed update, new version.
- **License:** GPL-3.0-or-later for the whole repo (ADR 0009).

## User stories

1. As a family member, I drop photos into a shared Drive folder or NAS share
   so they appear on the frame without touching the device.
2. As the owner, I want several folders from different accounts shown
   together — no profile switching.
3. As the owner, I want each photo to show when and where it was taken, with
   the event name from the folder structure.
4. As the owner, I want runs of photos from one event at a time, with recent
   events favored — so the frame feels coherent instead of random.
5. As the owner, I want prev/next to walk back through what was just shown.
6. As the owner, I want to switch the frame off with the power switch and
   have it resume cleanly.
7. As the owner, I want a new device to provision itself from its own screen.
8. As the owner, I want updates to install unattended and roll back on
   failure.
9. As a third party, I want a documented reproducible build.