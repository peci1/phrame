# 0016 — Pre-convert cache: the final display file, JPEG, linked into place

- Status: Accepted (2026-12-26)

## Context

Showing a photo must trigger **no computation** (the product requirement that
made this design): on a Zero W an ImageMagick conversion takes ~3 s, a Drive
fetch seconds more, and compositing the caption another pass — so next/prev
felt sluggish and browsing was a chore. The first version of the pre-convert
cache (`0005`) cached only the *clean* conversion (a BMP) and copied it into
place, still fetching the original and composing the caption at display time.
That left computation on the photo-change path and doubled storage (a BMP is
~1.8 MB at 1024×600 vs ~200 kB as a JPEG).

Three facts shape the redesign:

1. **The caption is static per photo.** It is derived from the photo's indexed
   date and its folder path (FR-5) — nothing time-varying. It can therefore be
   baked in ahead of time, exactly like the tiles (which the engine's own
   conversion already reserves margins for). Only the weather stamp changes
   during the day; the product shows no weather, so it is left out of the
   cache.
2. **The display reads by content, not by name.** `fbi` is launched per photo
   with the display file's path; it never cares about the extension. The
   display file's *name* only matters to the WebUI, which serves the thumbnail
   names from the configuration.
3. **A hard link is free.** The cache and the display folder are on the same
   file system (the microSD), so the shown photo can *be* the cached file: no
   copy, no extra space, no write. A RAM-disk display folder (a different file
   system) then falls back to a copy — a few milliseconds for a ~200 kB JPEG —
   which is why no RAM disk is needed for speed.

## Decision

**The cache stores the final display file, and showing a photo links it.**

- A cache entry is `final.jpg` — the ImageMagick conversion (panel resolution,
  orientation, margins) with the plugins' `postprocess_photo` overlays (the
  phrame caption) and the tiles already put on it — plus its two WebUI
  thumbnails. Entries are JPEGs whatever `photo_convert_filename` says.
- The entry is keyed by the photo (`source` + `id`) and a **fingerprint** of
  only what changes the file's bytes: the conversion settings, the settings of
  the plugins that burn into the file (`postprocess_photo` — the phrame
  caption), the tiles configuration and `RENDER_FORMAT`, a manually bumpable
  version (`precache.py`). The engine version and the settings of the plugins
  that do not burn into the file are deliberately **not** part of it: a plain
  app update must not reconver the cache (the first version hashed the engine
  version and every enabled plugin's settings — tuning the ordering window or
  the watcher's quota invalidated all 1397 bench entries and burned ~2 h of
  hot reconversion). A release that changes the rendered bytes in a way the
  settings do not capture (a new ImageMagick or Pillow, a caption layout
  change, a font engine that starts or stops rendering captions) bumps
  `RENDER_FORMAT` by hand and the frames reconver exactly once, on that
  release. A fingerprint change re-converts; nothing else does. Versions: `"1"`
  was the settings-only fingerprint; `"2"` (current) is the first generation
  whose caption burn-in is known to render — the bench's `"1"` cache was filled
  while its font engine was unavailable (Stretch's FreeType lacks the symbol
  Pillow needs) and dropped captions silently, so it is reconvered once under
  `"2"`. On RPi OS Lite the font engine works out of the box, so `"2"` is just
  the baseline there.
- `Flow._fetch` looks the cache up **before fetching**: a hit returns the
  entry with no original fetched at all; `Pipeline.install` then hard-links
  `final.jpg` into the display file (copying only across file systems) and
  links the thumbnails. No fetch, no conversion, no composition runs on a
  photo change — a file link, well under a second.
- *(Superseded by ADR 0017)* a miss originally fell back to the engine's
  normal path (fetch → convert → compose); it now **skips** the photo — the
  selection only offers photos the watcher has converted, so a photo change
  can never convert.
- The watcher (`plugins/phrame_preconvert`) walks the engine's **photo index**
  — every source: the local folder (an SMB/NAS share arrives as a mounted
  local folder, ADR 0015), Google Drive (the original is downloaded to
  convert, then removed) and plugin sources (their `fetch_photo` hook) — so
  all photos go through the same pre-convert process.
- **Sources are read-only.** The local photo folder is mounted/kept read-only
  and the SMB share is mounted `ro` (ADR 0015): the watcher only reads a
  photo, writes its conversion into the cache, and never touches the source
  — no in-place overwrite, no temp file in the photo folder, no mtime change.
  A regression test runs the whole pass against a `0555`/`0444` source.
- Entries carry a **layout marker**; an upgrade that changes the cached format
  wipes the cache once (the watcher checks at the start of a pass, and never
  rewrites a current marker — SD wear).
- Entries are written atomically (temporary files renamed over the finals,
  `final.jpg` last) and swept of leftovers at boot, so the cache survives
  reboots and power cuts.
- **Conversions run in a forked child.** The caption burn-in is Pillow in the
  watcher's process: megabytes of image buffers per photo. On the bench those
  buffers fragmented the service heap — RSS grew ~30 MB/min even with a
  `malloc_trim(0)` after every photo, and the frame was headed for the OOM
  killer again (the first OOM loop had already killed it once). A child that
  converts and exits gives every byte back to the OS at once and the service
  heap stays flat. Forking is safe here: only the watcher thread survives the
  fork, the child never logs (`manager.disable` turns logging into a
  lock-free no-op), never touches the index database or the display, and
  copy-on-write protects the parent from anything the child corrupts. A hung
  child is killed after 15 minutes; a child that dies without reporting is a
  transient machine fault (ADR 0017).

## Consequences

- Photo switching is a file link: no CPU work, no SD read beyond the page
  cache, sub-second even on a Zero W. The kernel keeps shown photos hot in
  RAM, so a RAM-disk display folder would add nothing; if one is configured
  anyway, `install` copies (still fast) instead of linking.
- JPEG instead of BMP cuts the cache ~10× (a ~200 kB final vs ~1.8 MB clean
  BMP), so the quota holds ~10× more photos; `fbi` decodes a 1024×600 JPEG in
  tens of milliseconds — far less than the ~100–300 ms of launching `fbi`
  itself, which is why no BMP "last few photos" fast path is worth its
  complexity.
- The caption is burned in the background pass, not at display time: the
  display path composes nothing for cached photos. (Planned patch
  `0002-caption-composite-hook` is thereby largely moot.)
- The weather stamp is not cached; a frame that enables weather shows the
  stamp as of the pre-convert pass (the product shows no weather — if that
  changes, the fingerprint must include the weather settings).
- A photo whose caption/settings change is converted again on the next pass;
  until then it is **not shown at all** (ADR 0017: the selection only offers
  photos converted under the current fingerprint). The watcher's pass removes
  the folders of the previous conversions at its start: their entries can never
  be shown again, so keeping them only eats the quota.