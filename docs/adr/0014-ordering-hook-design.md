# 0014 — Wiring the ordering policy into the engine (hook design)

- Status: Accepted (2026-12-25); implemented 2026-12-26 as patch
  `0008-ordering-hook`, **approach (b)** chosen for event grouping.
- Amended 2026-12-26 (ADR 0018): the policy state is **no longer persisted in
  `source_state`** — the plugin keeps the window in a RAM file (`/dev/shm`,
  tmpfs). The companion patch `0009-keep-reserved-state` was removed with it.
- Amended 2026-12-27 (engine patch `0013-inprocess-update`): the photo change
  runs **in the service process**, so the window lives in the process (a
  module-level dict) instead of a RAM file — no `/dev/shm` file, no SD write;
  it resets when the service restarts or reboots.

## Amendment (2026-12-26, ADR 0018)

The design below persists the policy state in the photo index's `source_state`
under a reserved name, which costs one SQLite write per photo change (and one
read per pick). Two problems: the user does not want memory writes wearing the
SD card out, and does not need the prev/next memory to survive a boot. (The
design also assumed the plugin instance lives for the service's lifetime — it
does not: every photo change runs `epiframe prepare` as a fresh subprocess, so
process state cannot carry the window either.) The window therefore lives in
**`/dev/shm`** (tmpfs, `phrame-ordering.json`, configurable via the plugin's
`state_file`): it crosses the `prepare` subprocess boundary, survives photo
changes and service restarts, resets at reboot, and costs the card nothing.
Patch `0009-keep-reserved-state` became unnecessary and was removed; the hook,
the `candidates()` accessor and the `previous` direction are unchanged.

## Amendment (2026-12-27, engine patch `0013-inprocess-update`)

The photo change no longer runs `epiframe prepare` as a fresh subprocess: it
runs in the service process (the service's `InProcessRefresher`). The plugin
module therefore stays loaded across photo changes, so the window lives in the
**process** (a module-level dict in `phrame_ordering._plugin`) — no `/dev/shm`
file and no SD-card write. It survives photo changes and resets when the service
restarts or reboots (the user does not require it to survive a boot). The
`state_file` setting and `ramstate.py` are gone with it.

## Context

`plugins/phrame_ordering` (ADR 0013) is implemented and unit-tested, but the
engine has no way to ask a plugin to choose the next photo. The engine picks in
`src/epiframe/update/flow.py`:

```python
def _next(self, index, selection, failed) -> Photo:
    if bool(self.config.getint("randomize")):
        photo = index.random_photo(selection, exclude=failed)
    else:
        photo = index.next_photo(selection, after=failed)
    ...
```

`PhotoUpdate` runs **per photo change** (not a long-lived object), so any
policy state must be persisted between runs. The engine already persists the
last-shown photo (the `state` table) and gives every source a key-value
`source_state` store (`PhotoIndex.source_state` / `set_source_state` /
`remove_source_state`). Plugins are dispatched through
`PluginManager.with_hook(name)`, which returns the enabled plugins that
override the hook.

## Decision (the design of patch `0008-ordering-hook`)

1. **New hook.** Add `"select_photo"` to `HOOKS` in `plugins/base.py` and a
   default stub:

   ```python
   def select_photo(
       self,
       index: PhotoIndex,
       selection: Selection,
       failed: Photo | None,
       previous: bool = False,
   ) -> Photo | None:
       """Return the photo to show, or None to let ePiframe pick."""
       return None
   ```

2. **Wire the seam.** In `flow._next`, before the `randomize` branch, ask the
   plugins and use the first non-`None` answer:

   ```python
   for plugin in self.plugins.with_hook("select_photo"):
       photo = plugin.select_photo(index, selection, failed, previous=self.previous)
       if photo is not None:
           return photo
   # ... existing random_photo / next_photo fallback ...
   ```

   A plugin returning `None` (disabled, or `mode = recency_random`) leaves the
   engine's own selection untouched — the fallback is the safety net.

3. **The plugin implements the hook.** `phrame_ordering._plugin.Plugin` gains
   `select_photo`, which:
   - loads the policy state from `index.source_state("_phrame_ordering")`
     (`window`, `cursors`, `rng` — exactly `EventBatchPolicy.state()`),
   - restores it into a persistent `EventBatchPolicy` (the plugin instance
     lives for the service's lifetime, so the policy can be cached on it and
     re-synced from the index each run),
   - asks the policy for `next()` / `previous()`,
   - writes the state back with `index.set_source_state("_phrame_ordering", ...)`.

4. **prev/next.** The engine's `next_photo` command maps to the policy's
   `next()`; a `previous` command (new) maps to `previous()`. Both are exposed
   through the existing command/REST plumbing, so FR-9 (navigation does not
   silently stop playback) is handled by the policy keeping the dwell timer.

## The two design questions (resolved 2026-12-26)

- **Candidate memory / how the plugin reaches photos.** The engine's
  `PhotoIndex` is already **SQL-driven**: `Selection`/`Sorting` compile to
  `WITH candidates AS (...) SELECT ... FROM candidates` queries against the
  SQLite `photos` table, so photos are never fully loaded into memory and the
  data is not the constraint it first looked like. The real question is how the
  plugin groups by *event*, because the event is derived from the photo id (a
  folder path), not a column. Options, in rough order of preference:
  (a) add an `event` column populated at sync time (a small engine patch), so
  the plugin draws and fetches an event's run with plain SQL -- efficient at
  any library size, but it changes the schema; (b) the plugin queries the
  selection's `(id, created)` via the existing selection machinery and groups
  in Python -- fine for a family library (thousands of photos, a few hundred
  kB), with the 100k edge case documented; (c) materialise the event index in
  `source_state` during sync. The choice changes the patch's shape, so it
  should not be guessed; (b) is the pragmatic v1 and (a) the clean long-term
  fix. **Chosen: (b)** — the plugin groups the selection's `(id, created)` in
  Python through the new `PhotoIndex.candidates()` accessor (no schema change);
  the very large library is the documented edge case and (a) stays the
  long-term fix if one ever approaches it.
- **Policy lifecycle.** `PhotoUpdate` is per-invocation while the plugin
  instance is per-service; confirm the policy survives correctly across the
  `epiframe prepare`/indexer subprocess boundary and that concurrent
  background indexing cannot interleave a stale `source_state` write.
  *(Superseded by the 2026-12-27 amendment: the photo change runs in the
  service process, so the window lives in the process and there is no
  `source_state` write for background indexing to interleave.)*

## Applied (2026-12-26)

Landed as `0008-ordering-hook` (the `select_photo` hook, the
`PhotoIndex.candidates()` accessor, and the `previous` direction threaded
through `PhotoUpdate`, `Trigger.PREVIOUS_PHOTO` / `Frame.previous_photo()`,
`prepare --previous` and a `previous` command). Host-tested in
`test/unit/test_ordering_hook.py`; the device checks in the test plan below
still apply. `0009-keep-reserved-state` landed the same day and was removed
again by the amendment above (the window is a RAM file, ADR 0018).

## Test plan (when applied)

- Host: a plugin implementing `select_photo` is found by `with_hook`; a plugin
  returning `None` falls back to `random_photo`/`next_photo`; the window lives
  in the process (a module-level dict) and never touches the photo index.
- Pi: boot to first photo with the policy active; prev/next walk a run and a
  batch boundary; a photo change keeps the window (a service restart or reboot
  resets it, ADR 0018); a 100k-photo index stays within the memory budget.