# 0017 — Conversion status records: the engine picks only converted photos

- Status: Accepted (2026-12-26)

## Context

ADR 0016 made showing a photo a file link — but only for photos the watcher
had already converted. A photo the watcher had not reached yet still fell back
to the engine's normal path (fetch → convert → compose): a ~5 s stall on a
Zero W, exactly what the pre-convert cache exists to avoid. With a 1397-photo
library the watcher needs ~2 h to fill the cache, and every photo change in
that window could hit an unconverted photo.

The fix needs one piece of knowledge the display does not have today: **which
photos are ready to show**. The cache itself cannot answer it — an entry says
nothing about photos that were never converted, never about *why* a conversion
failed (a truncated JPEG, an unreadable share, a resolution ImageMagick
refuses), and retrying such a photo on every pass wastes the single CPU.

## Decision

**Record what the watcher made of every photo in the index, and let the
selection offer only the converted ones.**

- A `conversion_status` table in the engine's photo index (schema 5, engine
  patch `0006`), one row per photo the watcher has a record of:
  - **converted** — with the fingerprint of the conversion the ready file was
    made under (ADR 0016), so a settings change re-converts and re-records;
  - **failed** — with the reason (`ImageMagickError: ...`, a read error, an
    unreachable share): a fact about the photo (an error of the machine
    records nothing — see "Transient machine errors" below);
  - a photo **without a row is not-yet-converted** — the default; no row is
    written until there is something to record (SD wear).
- A record refers to the photo's **time** (`created`): a changed file (new
  mtime / Drive time) invalidates the record — the photo converts again, and a
  failure is retried for the new file. A failure is otherwise **never
  retried**: the photo is skipped, not re-attempted every pass.
- `Selection.converted_under` (a fingerprint) restricts the candidates to the
  photos converted under that conversion **whose file did not change since** —
  the photo update builds its selection with the current fingerprint
  (`precache.conversion`), so:
  - picking a photo **can never trigger a conversion** — the fetch-and-convert
    fallback of `0005` is gone from the flow;
  - a photo whose entry went missing in between (quota-evicted, removed by
    hand) is **skipped** (marked shown, the next candidate tried), never
    converted on the spot;
  - when nothing is ready the error says how far the watcher got
    (`N indexed, M pre-converted, K failed, J not yet converted`).
- The watcher writes the records (one short transaction per photo; the index
  stays open for the pass but no read cursor is ever held open — the
  `database is locked` lesson of `0b2c418`):
  - a converted photo with its entry in the cache is recorded **converted** —
    entries made before the records existed are **backfilled**, not converted
    again;
  - a conversion exception records **failed** with the reason;
  - a recorded-converted photo whose entry is gone is cleared back to
    not-yet-converted (the engine must not offer it while its file is missing);
  - quota eviction clears the records of the evicted photos;
  - records of photos gone from the index are pruned (the table must not grow
    with removed photos).
- The watcher walks the index **newest first**: after a cold start the photos
  people want to see are the first ones ready.

### Transient machine errors are not photo failures (added after the bench OOM loop)

During the bench's OOM loop the watcher recorded **968 healthy photos as
failed** — the errors were `[Errno 12] Cannot allocate memory` on the exec of
`convert`, `Insufficient memory` mid-conversion, the OOM killer's SIGKILL and
loader `failed to map segment` failures, all between 11:51 and 13:26. Under
"failed is never retried" the cache fill stopped and 69% of the library was
excluded for a machine problem.

The classification is now explicit (`phrame_preconvert._transient`): an error
whose text matches the memory-pressure family — ENOMEM / `Cannot allocate
memory`, `Insufficient memory`, `std::bad_alloc`, loader `failed to map
segment`, fork `EAGAIN` — records **nothing**: the photo stays not-yet-converted
and a later pass retries it, so once the memory is back it converts like any
other photo. So does **any bare `convert: exit code <n>`** (any number): the
engine only produces that form when `convert` exited nonzero with *empty*
stderr, and every photo-level failure ImageMagick detects writes decoder
diagnostics to stderr — a bare exit code therefore always means an outside
kill (a service restart SIGTERMs `convert` and ImageMagick exits with status
15, verified on the bench where a healthy photo was recorded failed this way;
the OOM killer's `-9`, a segfault's `-11` arrive the same way). A failure with
decoder diagnostics is a photo fact, whatever its exit code.
The engine's own `broken` table uses the same philosophy (failures are counted;
a photo gets another chance when its file changes).

Everything else — a broken file, an unsupported format, a resolution ImageMagick
refuses, an unreadable file — is a fact about the photo: recorded **failed**
with the reason and never retried until its file changes. A transient failure
is logged at debug level and counted in the pass summary (`N deferred
(transient machine errors)`), never as a per-photo warning — a machine under
pressure would otherwise log the same error per photo per pass (the caption
plugin's log-once lesson).

## Consequences

- A photo change is *always* a file link or a skip — never a conversion. The
  worst case is a skipped photo (the update tries the next candidate, up to
  three), and with an empty cache the frame shows nothing until the watcher's
  first conversions land (minutes, newest first) — the honest trade of
  "never convert on display".
- A failed photo stays failed until its file changes: no CPU is spent on a
  truncated JPEG every pass, and the reason is in the index (and so can be
  shown in the WebUI / reported).
- A machine under pressure defers rather than excludes: during an OOM window
  the watcher retries the unconverted photos every pass (a failed exec is
  milliseconds) and converts them as soon as the memory is back. The cost of
  the classification is that a photo which *always* fails under memory
  pressure is retried every pass — accepted: such a photo costs a handful of
  milliseconds per pass, and permanently excluding healthy photos was worse.
- The 968 bench records made during the OOM loop are machine artifacts, not
  photo facts; they are cleared once (`DELETE FROM conversion_status WHERE
  status = 'failed'` on the bench index) so the watcher retries them.
- The gate is the fingerprint, so a settings change (panel size, caption
  style) makes *every* photo not-yet-converted until the watcher re-converts
  it — the frame goes dark for the duration of the re-conversion. Accepted:
  settings changes are rare, deliberate acts, and the alternative (showing
  stale-caption photos) was rejected in ADR 0016.
- The records live in the engine's index database: one file, the engine's own
  backup/sync story covers them, and the selection gate is a single SQL join
  (no cross-database lookups on the photo-change path).
- `Pipeline.prepare`/the fetcher remain in the engine (unused by the flow):
  the engine keeps its upstream shape, the product layer decides what the flow
  does. The `interval_mult` hot word (driven by the fetched file's comment) is
  inert in pre-convert-only mode — the product does not use it.