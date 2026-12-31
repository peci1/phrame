# 0012 — Retire the old root-run updater after migration

- Status: Accepted (2026-12-25)

## Context

The deployed frames still run `updater/periodic-updater.sh` as **root** on a
30-minute timer: `git fetch origin master` then `git stash && git reset --hard
origin/master`, plus 14 ad-hoc numbered `update_scripts` (one installs a `.deb`
from an unverified third-party URL, one does `chmod -R 777` on the photo
directory). `updater/version` says 34 while script 35 exists. The local clone's
`origin` is already GitHub — it is the *devices* still pointing at the old
Bitbucket remote, which is why pushing to GitHub deploys nothing.

## Decision

Retire `updater/` entirely, after a **one-shot migration playbook**
(`deploy/ansible/roles/migrate`) runs on each device. The playbook must:

1. repoint `origin` to GitHub,
2. stop and disable `periodic-updater` and the root-run units,
3. remove the ad-hoc `update_scripts` mechanism,
4. install the signed artifact and the update agent,
5. enrol the device (identity + keys) and verify the health gate,
6. report back.

Until it runs, pushing to GitHub deploys nothing — the reported symptom.

## Consequences

- `updater/` is deleted only in stage 7, after the migration playbook has run.
- The old mechanism is destructive (`git reset --hard`), unverified, root-run
  and unreproducible; none of that survives.
- The fleet-migration path is part of FR-13/FR-14 acceptance.

## Amendment (2026-12-31) — the fleet is reflashed, not migrated in place

The migration path above was never used. The decision for this fleet is to
**flash a fresh microSD** into every frame rather than migrate the existing
installations in place, so there is no old state to carry over and the
one-shot playbook has nothing to do.

Accordingly:

- `deploy/ansible/roles/migrate` and `deploy/ansible/migrate.yml` are **removed**.
- The retired `updater/` tree (the old root-run updater and its `update_scripts`)
  is **removed** from the repository. It lived only on the already-deployed
  frames; a freshly flashed frame never receives it. The new update mechanism is
  the engine's health-gated A/B updater (`deploy/device/phrame-update.*`,
  ADR 0004) plus ansible-pull for OS/config.
- The `legacy/` tree (the original daemons kept for reference since the
  revival) is **removed** as well: with the fleet reflashed there is nothing to
  migrate from and nothing to keep it beside; the original implementation stays
  reachable through the git history.
- The old mechanism keeps running on any frame that has *not* been reflashed
  until that frame is replaced; nothing in this repository drives it any more.