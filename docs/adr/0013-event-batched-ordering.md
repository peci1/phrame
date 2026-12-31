# 0013 — Default ordering: event-batched runs

- Status: Accepted (2026-12-25) — amends FR-7/FR-8 from the original plan

## Context

The original plan's default ordering was per-photo recency-weighted random with
date/location suppression. The user revised it: they prefer to watch **runs of
a handful of photos from a single event**, time-ordered within the event,
rather than pure per-photo randomness. Event grouping is cheap here because the
event name already comes from the subfolder structure (same source of truth as
the caption's event text).

## Decision

The default ordering mode is **event batching**:

- Show runs of **5–10 consecutive photos from one event**, sorted by `taken_at`
  (the whole event if it holds fewer than 5; a single-photo event is a batch
  of one). Runs never wrap across the end of an event — chronology inside a
  run wins over run length, so the closing run of a large event may be shorter
  than `batch_min`.
- Draw the *next event* with the recency weighting and novelty suppression from
  before, but at **event granularity**: `event_weight = recency_factor(latest
  taken_at) * novelty_penalty(event)`, suppressing an event for the last ~3
  batches after it was shown. All constants configurable.
- A per-event **cursor** is kept with the window so a return visit resumes from
  a different point instead of replaying from the start; it wraps at the end of
  the event.
- **prev/next** walk *within* the current run; exhausting the run draws a new
  batch, and stepping back past a run's start lands on the previous batch from
  the recent window. The window (default 64) is kept in a RAM file (`/dev/shm`,
  tmpfs): deterministic across photo changes and service restarts, reset by a
  reboot — and it costs the SD card nothing (ADR 0018). Only the window and the
  cursors are kept — the RNG state is not (it is the bulk of the serialised
  state and the draw sequence needs no continuity).
- Deterministic tie-break by `remote_id` for identical `taken_at`; dates clamped
  by the existing precedence rules before grouping.

Pure recency-random per photo is kept as an alternative mode, not the default.

## Consequences

- **Event grouping is shared with `plugins/phrame_captions`** — the same
  subfolder rules and per-source override map define "event", so a caption and a
  batch always agree. Photos with no derivable event fall back to a
  `(source, top-level folder)` bucket, keeping their chronology.
- Ordering now depends on event metadata, so **stage 4 (captions/event
  extraction) is a hard prerequisite for stage 5 (ordering)**. Build event
  extraction first inside stage 4; ordering consumes it.
- New SQLite rows: `event_cursors(event_id, position, last_shown_batch)`; reuse
  the `shown` window table for prev/next.
- New config block under the device profile:
  `ordering.{mode,batch_min,batch_max,recency_half_life_days,event_novelty_batches}`.
## Amendment — the event is the subpath below the source root (2026-12-26)

The first bench deployment exposed two gaps in the event derivation:

- The engine's local source ids are the **full paths as configured**
  (`/home/pi/photos-orig/...`), so the folders above the configured local root
  (`home`, the user) were mistaken for event folders — every caption read
  `· pi`. The id is now stripped of the configured local root
  (`phrame_common.event.relative_to_root`, applied by both the caption and the
  ordering plugin for `Local` photos) before the rules run; a photo at the root
  carries no event and falls back to the source bucket.
- The family's tree is `person/event/...` and the old captions read
  `date Person - Event` (`09. 11. 2013 Martin - Promoice magistr`). A
  single-folder event also merges two people's identically-named events
  (`Milan a rodina/Amerika` vs another `Amerika`). The event is now the whole
  subpath below the root, joined with `" - "` (`Martin - Slovensko`), which is
  the new default `event_depth=path`; `last` and the 1-based levels remain for
  shallower or different trees. Captions and batches keep agreeing because both
  read the same rules.

## Amendment — an exclusion is not a focus (2026-12-29)

The Sources tab can hide a whole event from the phone, which pulls apart two
things this ADR left as one:

- **A focus is a visit, an exclusion is a decision.** "Show only this event"
  stays momentary — tmpfs (`/run/phrame/event-focus.json`), cleared by a reboot.
  Hiding an event is curation: it lives in `/var/lib/phrame/excluded-events.json`,
  outlives the reboot and is written only when the owner changes it (ADR 0018).
  The no-event group (an empty `photos.event`) hides like any other name; the tab
  labels it `(bez názvu)`.
- **The excluded set is part of the grouping cache key**, so hiding or showing an
  event takes effect at the next photo change — no restart, and no new engine
  endpoint (ADR 0020 keeps the series small).
- **Hiding the event a focus sits on ends that visit**: the focus is dropped and
  the hidden run leaves the recent window together with its cursor, so `previous`
  cannot walk back into it.
- **Hiding everything must not blank the frame**: when the list would drop every
  event, nothing is dropped, the whole library is shown, and the reason is
  logged. A list that cannot be read — missing, empty or garbled — excludes
  nothing rather than stopping the slideshow.
- The event of the drawn photo is reported to `/run/phrame/current-event.json`
  (tmpfs, like the focus) so the main tab can offer "play this event" for the
  photo on screen.

## Amendment — fresh photos and a shallower novelty floor (2026-12-31)

The owner asked for newly added photos to surface quickly: a photo taken in
the last week should show up about half the time, and photos already shown
should be able to come back the same day.

- **Fresh anchoring.** A photo taken within `fresh_window_days` (7 by default)
  is *fresh*: with `fresh_share`'s probability (0.5 by default) a draw anchors
  its run at a fresh photo — the run starts at the photo, keeps the usual
  length and swing, never wraps — so the freshly taken photo is the first one
  shown and the draw picks its event with it. The weighted draw runs for the
  other half; with nothing fresh in the library the draw is exactly the old
  one. Both knobs are configurable entries of the plugin.
- **The anchored run moves the event's cursor** like any run, so a return
  visit continues after the fresh photos instead of replaying them.
- **`novelty_floor` raised from 0.02 to 0.1.** At 0.02 the suppression of a
  just-shown event was near-absolute and a photo shown today could not come
  back today; at 0.1 the other events still outweigh it, but it stays
  reachable within the day.
