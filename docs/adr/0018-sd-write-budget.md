# 0018 — SD-card write budget: what may write, what must not

- Status: Accepted (2026-12-26)
- Amended later the same day, at the user's suggestion: the ordering window
  moved **out of `source_state`** into a RAM file in `/dev/shm` (tmpfs) — it
  still crosses the `prepare` subprocess boundary, but now at zero SD-card
  cost. Patch `0009-keep-reserved-state` was removed with the move.
- Amended 2026-12-27 (engine patch `0013-inprocess-update`): the photo change
  runs in the service process, so the window lives in the process (a
  module-level dict) — no `/dev/shm` file at all; still zero SD-card cost.
- Amended 2026-12-28 (engine patch `0021-journal-logging`): the engine gated
  console output on `sys.stdout.isatty()`, so **under systemd (no TTY) the log
  went only to the file and never reached journald** — the "logs go to stdout"
  promise below was not actually kept by the engine. The patch makes the engine
  emit to the console whenever no log file is configured, so `log_files=`
  empty + systemd really means "logs to the journal, nothing on the SD card".
- Amended 2026-12-29 (event exclusion): hiding an event on the Sources tab is
  **one new persistent write** — `/var/lib/phrame/excluded-events.json`, written
  only when the owner changes what is hidden and never per photo change; the
  ordering plugin only reads it. It joins the approved writers below under rule
  6. The momentary focus and the drawn-event report stay in tmpfs and cost the
  card nothing.

## Context

The frame lives on a microSD card and is expected to run unattended for months
(FR-13/FR-14). Flash wear, not crashes, is the dominant long-term failure mode,
so every recurring write on the card is a product decision. The product
requirement was restated by the user on 2026-12-26:

> Ideally, it would be only photo download/convert, photo db updates and
> OS/app updates. I don't need persistent logs and I don't even need the
> next/prev memory to survive boot. What I need is to not wear out the SD card.

So the acceptable write budget is:

1. **photo download/convert** — Drive downloads (work dir), the pre-convert
   cache (`final.jpg` + two WebUI thumbnails per photo, atomic writes),
   LRU-evicted under the cache quota;
2. **photo db updates** — the engine's `photos.db` (sync state, shown flags,
   conversion records) and the watcher's records;
3. **OS/app updates** — unattended-upgrades, ansible-pull, the engine updater's
   A/B slots.

Everything else either must not write at all, or must be rare, bounded and
state-change-driven.

## Inventory (bench-verified 2026-12-26, `pi@192.168.1.205`)

Measured on the Zero W bench (Raspbian Stretch at the time; the target image is
RPi OS Lite — the sources below are the same, the fixes are folded into
`deploy/image/customise.sh`, `deploy/ansible/roles/base` and
`deploy/device/sd-hardening.sh`).

### Approved writers (in the budget)

| Source | What it writes | Shape | Verdict |
|---|---|---|---|
| Pre-convert cache (`data/preconvert/<source>/<fingerprint>/<hash>/`) | `final.jpg` + `thumb.jpg` + `orig_thumb.jpg` per photo, written atomically (temp → rename) | bursty during cache fill / reconversion, then idle; bounded by the quota (6 GB) with LRU eviction | **approved** — this is "photo convert"; one full fill of the 1397-photo library ≈ 120 MB |
| Drive download work dir (inside the cache) | original photo bytes, deleted after conversion | transient per new photo | **approved** — "photo download" |
| `photos.db` (photo index) | sync state, shown flags, conversion records; `journal_mode=delete` (rollback journal, one fsync per transaction) | small transactions per photo change (≈10 min) and per watcher record; DB itself ≈600 kB | **approved** — "photo db updates" |
| OS updates | apt/unattended-upgrades writes | rare, bursty | **approved** |
| App updates | engine updater A/B slots, ansible-pull checkout (git objects only when the repo changed; `FETCH_HEAD` otherwise) | rare, bursty | **approved** |
| Excluded events (`/var/lib/phrame/excluded-events.json`) | one small JSON file (`{"events": [...]}`), temp file → rename, UTF-8 so the owner can read it over ssh | written **only when the owner hides or shows an event** on the Sources tab — a rare, human-driven curation action; the ordering plugin only *reads* it, once per photo change | **approved** (rule 6) — this is the one new persistent write of the event-exclusion feature, and it is not recurring. Its tmpfs neighbours cost nothing: the focus (`/run/phrame/event-focus.json`) and the drawn event (`/run/phrame/current-event.json`) are RAM files, cleared by a reboot |

### Writers removed or tamed by this ADR

| Source | Before (bench-measured 2026-12-26) | Change |
|---|---|---|
| **Ordering window** | one `source_state` SQLite write per photo change (patch `0009-keep-reserved-state` existed only to protect it); the persisted blob is not small — the RNG state serialises to several KB per write | window moves **out of the photo db entirely** into a RAM file in `/dev/shm` (tmpfs), `phrame-ordering.json`, replaced atomically per change. It still **must** cross the `epiframe prepare` subprocess boundary (one fresh process per photo change, so process state would reset every change and break prev/next), but tmpfs gives that with **zero SD-card writes** and no `fsync` (tmpfs has no backing store). Only `window` + `cursors` are kept — the multi-KB RNG blob is dropped. The window survives photo changes and service restarts and resets at reboot, which the user does not require. Patch `0009-keep-reserved-state` is removed with the move |
| **Engine log file** (`logs/ePiframe.log`; 5.6 MB on the bench since the 2026-12-25 deploy, with gz rotation) | engine default `log_files=logs/ePiframe.log` in `config/config.cfg` | set `log_files=` (empty) in the product config **and** engine patch `0021-journal-logging`, which drops the `isatty` gate that kept the engine off stdout under systemd; logs go to stdout → journald only |
| **rsyslog** (enabled + active on the bench; `/var/log` = 20 MB: `daemon.log` 8.3 M, `syslog` 7.9 M, `auth.log`, `kern.log`, `messages`, rotations) | duplicates journald to `/var/log/*.log` | disabled — journald is the only logger. This, not journald, is where the bench's disk log growth came from |
| **journald storage** | already **volatile** on the bench (`Storage=auto` with no `/var/log/journal` → journal in `/run/log/journal`); no persistent journald writes were happening | a drop-in (`Storage=volatile`, `RuntimeMaxUse=32M`) makes this explicit and capped on every device, and stops a persistent `/var/log/journal` from appearing on base images that default to it (e.g. Raspberry Pi OS) |
| **Swap on the SD card** (`/var/swap`, 100 MB file, ~42 MB actively in use, priority -2) | dphys-swapfile | replaced by **zram** (`/dev/zram0`, lz4, 150 MB) via `phrame-zram.service`; the SD swapfile is removed. A 512 MB machine still needs a swap safety valve for conversion spikes — it just must not be on flash |

### Writers checked and found benign (no change)

| Source | Why it is fine |
|---|---|
| Display files (`photo.jpg`, `photo_thumb.jpg`, `origphoto_thumb.jpg`) | **hard links** to the cache entries (verified: nlink=2) — a photo change links, it does not write |
| `stats.db` (WebUI charts, `show_stats=1`) | batched write every 5 min, tiered retention (day/week/month/year tiers) — bounded (≈1.7 MB after 1.5 days, growth stops at the tier horizon); it is telemetry, not a log. Can be turned off with `show_stats=0` if a deployment wants zero chart writes |
| `unclean.json`, `display.json`, `schedule.json`, `plugin_problems.json`, `secret.key`, `users.db` | written only on state changes (service start/stop, settings change, plugin problem, first run, account change) — rare by design |
| `photos.db.lock`, `display.lock`, `plugin_problems.json.lock` | `flock` files, never written |
| SMB mount + local photo folder | read-only sources by invariant (ADR 0015/0016, regression-tested against a `0555` folder) |
| `fbi`, watchdog, NTP, kernel | no SD writes (watchdog pokes `/dev/watchdog`) |
| `/boot` (vfat) | written only on kernel/update installs |
| root filesystem | mounted `noatime` (verified) — reads cause no writes |
| SSH logins (`wtmp`/`btmp`) | per-login records; operational, not product, and negligible |

## Decision

The product's SD-write invariants, binding on all code and deployment layers:

1. **Only the three approved categories write on a recurring basis**: photo
   download/convert, photo db updates, OS/app updates.
2. **Nothing writes on a timer faster than every few minutes**, and every
   recurring write is either event-driven (a photo change, a sync) or bounded
   by a quota/retention horizon.
3. **No persistent logs**: journald is volatile and capped; the engine writes
   no log file; rsyslog is not installed. Debugging happens over SSH while the
   frame is reachable, or by temporarily flipping `Storage=auto`.
4. **The prev/next window is process state**: the photo change runs in the
   service process (engine patch `0013-inprocess-update`), so the window lives
   in the process (a module-level dict) — deterministic across photo changes,
   reset when the service restarts or reboots, which the user does not require
   (the requirement text: "I don't even need the next/prev memory to survive
   boot"). It costs the card nothing and needs no file. Anything that must
   survive a reboot goes through the *photo db* (approved) — never through a
   side-channel write per photo change.
5. **Swap is zram, never the SD card.**
6. **New disk writers must justify themselves here.** A plugin or patch that
   adds a recurring write updates this inventory in the same change.

## Consequences

- The frame's steady-state SD write traffic (no cache refill, no updates) is
  essentially zero: a photo change links display files and writes a handful of
  small `photos.db` transactions every 10 minutes; stats batch once per 5
  minutes (bounded); everything else is idle.
- During a cache fill or reconversion the card works hard by design (the
  approved category); the quota bounds the total.
- The ordering window costs the card nothing: it is process state (a
  module-level dict), so there is no file and no write at all. It survives
  photo changes; a service restart or reboot starts a fresh window (the first
  change draws a new batch), which the user has accepted. FR-8's determinism
  holds across photo changes; the window is simply not a boot-persistent
  structure any more.
- Volatile journald means logs do not survive a reboot — accepted explicitly;
  the health endpoint, `unclean.json` and the conversion records carry the
  facts that matter across boots.
- The bench keeps a device-side copy of these changes
  (`deploy/device/sd-hardening.sh`, idempotent) until the ansible roles and the
  image recipe carry them for the fleet; both do (base role + `customise.sh`).
