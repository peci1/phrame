# 0020. How the build obtains the ePiframe engine source

- Status: **Accepted** (2026-12-31) — the maintainer chose the submodule
  path; see the amendment at the bottom. The analysis and recommendation
  below are kept as recorded (the recommendation was A; the decision went
  with a submodule whose fork carries the series as commits — B's mechanism
  without a patch series, and D's content).
- Related: ADR 0002 (two tracks), the engine fork
  <https://github.com/peci1/ePiframe> (branch `phrame`).

## Context

The product does not ship ePiframe as a package. The frame **builds the engine
on the device**: `phrame-update.sh` / `phrame-bootstrap.sh` pull the pinned
*signed* revision of this repository, run `deploy/build-engine.sh`, which
applies the `patches/epiframe/` series onto `vendor/epiframe/` and produces
`epiframe-src.tar.gz`; `setup.sh` then installs it into the inactive A/B slot.
So at build time the frame needs the ePiframe source tree **locally**, and the
whole build rides on one network fetch — the signed product repo.

Today `vendor/epiframe/` is a **read-only vendored copy** (570 files) pinned to
upstream `v2.5.0` (`aaa5b51`), with the product's changes kept as a 27-patch
series (`patches/epiframe/0004…0030`) applied at build time. The maintainer
also owns a GitHub fork of ePiframe, which is currently only a place of record —
the build does not consult it.

The question on the table: keep the vendored copy, or move to a **git
submodule**, or have the build **clone a locked commit** from the fork instead?

## The options

### A. Vendored copy + patch series (status quo)

The engine source lives in this repository; the build applies the patch series.

**Pros**

- **One fetch, one signature.** The frame already pulls and verifies this repo;
  the engine source arrives with it. No second repository, no second trust
  decision, nothing new to fail on a device that is powered off most of the
  time and must update unattended.
- **Offline-reproducible and auditable.** The exact tree that runs is in the
  signed, tagged release. `verify.sh` + the tag cover the engine source exactly
  as they cover the product code. A third party can reproduce a frame from the
  repository alone (FR-14).
- **No git mechanics on the device.** No submodule init, no detached-HEAD
  handling, no clone-at-build-time — each of which is a failure mode on a
  BFU target with a possibly flaky network.

**Cons**

- The repository carries ~570 upstream files; the engine source dominates it.
- Refreshing upstream is manual: re-copy the tree, rebase the series (the
  procedure is in `VENDOR.md`).
- Patch drift is possible if the series is not rebased against upstream
  releases (mitigated by keeping it small and orthogonal — see below).

### B. Git submodule (the fork, pinned commit) + patch series

`vendor/epiframe` becomes a submodule of the maintainer's fork at a pinned
commit; the build still applies the patch series on top.

**Pros**

- The product repository stops carrying the engine source; upstream/fork
  updates are a submodule-pointer bump.
- Clean separation of "upstream engine" from "product".

**Cons**

- **The on-device build gains a second fetch.** `git submodule update --init`
  pulls another repository (the fork) over the network at update time — a new
  trust boundary and a new way to fail, on the one machine that must never
  need a keyboard.
- Submodule ergonomics on a headless device (detached HEAD, recursive clone,
  `git config` quirks) are a recurring support cost for little gain at this
  scale.
- The patch series still has to be applied on top, so this does not remove the
  drift problem — only the vendored copy.

### C. Build clones a locked commit from the fork (no vendoring, no submodule)

`build-engine.sh` clones the fork at a recorded commit instead of using a
vendored tree.

**Pros**

- Smallest product repository; the locked commit is explicit and reviewable.
- Upstream updates are a one-line change to the recorded commit.

**Cons**

- **The build cannot happen without the network and the fork host.** If GitHub
  (or the fork) is unreachable, no frame can build or update — the opposite of
  the BFU/offline posture.
- The cloned source is outside the signed repository's blast radius: the
  signature covers the *record* of the commit, not the bytes it resolves to
  (a force-pushed or rewritten fork commit would silently change what builds).
- Same on-device git/clone failure modes as B.

### D. (Orthogonal) bake the patch series into the fork

Instead of a patch series, commit the product's changes into the fork, so the
fork *is* "ePiframe + phrame" and any of A/B/C consume it directly.

**Pros** — no patch series to rebase; one source of truth for the engine.

**Cons** — the fork permanently diverges from upstream, so taking upstream
updates becomes a merge rather than a rebase; the clean "upstream + thin,
orthogonal series" separation (which keeps each patch reviewable and
upstreamable) is lost. **Not recommended while the series is small.**

## Recommendation

**Keep A (the vendored copy), and keep the series small and rebasable.** The
decisive facts are that the engine is built *on the device* and that the whole
update rides on *one signed fetch*: vendoring makes the build self-contained,
offline-reproducible and auditable, and adds no network or git failure mode to
a brick-free-update target. B and C both move the engine source behind a second
network fetch and a second trust decision, which is the wrong trade for a small
fleet of unattended frames. D is worth revisiting only if the series ever grows
large enough that rebasing hurts more than upstream divergence.

If the repository size or upstream-refresh cost ever dominates, the least-bad
next step is **B** (submodule), not C — but the on-device build would then need
to fetch and verify the submodule too.

## The patch series today (consolidation note)

The series is 27 patches (`0004`–`0030`). They are mostly *distinct* features
added incrementally, but there are consolidation candidates and one redundancy
worth a maintainer decision:

- **Lazy imports:** `0004-lazy-google-auth-imports` and `0009-lazy-imports` are
  the same idea (keep import cost off the photo-change hot path) landed in two
  steps. They could be squashed into one.
- **Event column:** `0018-preserve-events` fixes a defect in `0015-event-column`
  (re-sync blanked the plugin-owned `event`). Folding 0018 into 0015 would tell
  the story in one patch.
- **Display backends:** `0011-fbdev-display`, `0016-inprocess-hdmi-display` and
  `0020-fim-display` are three generations of the display path. The frame now
  runs fim (`0020`); whether 0011/0016 are still reachable (the fbi fallback)
  decides if they can be dropped — this needs a hardware answer, not a guess.

Squashing the first two is low-risk; the display trio should not be touched
until the fbi fallback's fate is settled on real hardware. None of this changes
the vendoring decision above — the series stays a series either way.

### Why the squashes are deferred (measured 2026-12-29)

Squashing is cheap in *patch* terms and expensive in *reference* terms. A patch
number is a name the rest of the repository uses: `0005`, `0015`, `0022` and
friends appear in roughly seventy places across the ADRs, the plugin comments
and the tests ("patch 0022 (schema 7)", "the `0006` gate", …), and those
references are how a reader connects a behaviour to the code that produces it.
Removing two patches renumbers everything after them, so the squashes would
touch every one of those references — or leave gaps in the numbering, which is
its own confusion for whoever reads the series next.

The benefit is two fewer patches when rebasing onto a new upstream tag. That is
real but small, and it is largest exactly when the series is being regenerated
by hand anyway. **The decision is to fold the squashes into the next scheduled
rebase**, where the numbering is rewritten once and every reference is updated
in the same change, rather than to spend a change of its own on it now. The
display trio stays untouched until the fbi fallback's fate is settled on
hardware, as above.

## Amendment (2026-12-31) — the vendored copy became a submodule

The maintainer decided to convert the vendored copy into a **git submodule**
of the fork: `vendor/epiframe` is a submodule of
<https://github.com/peci1/ePiframe> tracking the branch `phrame`. The fork
carries upstream `v2.5.0` (`aaa5b51`) plus the product's changes as commits —
the former `patches/epiframe/` series imported as 27 commits in series order
(option D's content, with B's mechanism and no patch series on top). There is
no patch series in this repository any more; the fork's history is the record,
and the squashes deferred above are moot.

What changed mechanically:

- `vendor/epiframe/` is a submodule (pinned commit in the index, branch
  `phrame`); `patches/epiframe/` and `deploy/install-patched-engine.sh` are
  gone; CI checks the submodule out instead of applying a series.
- `deploy/build-engine.sh` packs the submodule tree instead of applying a
  series; `phrame-update.sh` / `phrame-bootstrap.sh` run
  `git submodule update --init vendor/epiframe` before building, so the
  working tree matches the commit the signed release pins.
- `MANIFEST.json`'s engine pin is the submodule's gitlink commit
  (`make-manifest.py` reads it from the index).

The recommendation's concerns still stand as recorded — the on-device build
gains a second fetch, and submodule ergonomics on a headless device are a
support cost. The maintainer accepted both in exchange for a product
repository that no longer carries the engine source and engine updates that
are a submodule-pointer bump. The second-fetch risk is bounded the same way
as before: the fork is public, and the signed, tagged release records the
exact engine commit (manifest + gitlink), so a frame builds precisely the
bytes the release names.

Upstream refresh is now: merge an upstream tag into the fork's `phrame`
branch (a merge, not a rebase — the divergence option D warned about, now
accepted), then bump the submodule pointer in a signed release.

The in-repo references to patch numbers (`0005`, `0015`, `0022`, …) predate
this change: they name the series patches, which the fork's history no longer
carries under those numbers — its commits are descriptively named, one per
former patch, in series order. The mapping stays recoverable: this
repository's git history holds `patches/epiframe/` (series file and all patch
bodies) up to the commit before the conversion.