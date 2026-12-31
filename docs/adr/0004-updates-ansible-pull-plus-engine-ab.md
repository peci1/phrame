# 0004 — Updates: ansible-pull for OS/config, engine updater for app A/B

- Status: Accepted (2026-12-25)

## Context

The frames are **off most of the time** and have no keyboard, so updates must
be pull-based and fully unattended. The user knows Ansible well. Two distinct
update concerns exist: OS/config (packages, units, roles, watchdog) and the
application (engine + plugins). The engine already ships an updater with
automatic rollback of version and settings.

## Decision

Two mechanisms, each doing one job:

- **ansible-pull** on a jittered, persistent systemd timer pulls a **signed**
  config repo and applies idempotent roles (base, network, users, watchdog,
  phrame, updates). It never touches the app slot.
- **The engine's own updater** handles the application A/B swap with its
  rollback, extended with a **health-heartbeat commit gate** (stage 7): the
  new version commits only after the device reports healthy within a window,
  otherwise the previous version *and* settings are restored and failed
  releases are recorded and skipped.

OS package updates stay on `unattended-upgrades` with a reboot window; the
reboot after an app update is what commits it.

**Major OS upgrades are deliberately not automated.** There is no OS-level
A/B (single rootfs, ADR 0010), so an unattended `dist-upgrade` that fails
mid-way could brick a frame; with the base pinned to Trixie (ADR 0003,
amended — supported into the 2030s) the fleet should not need one within its
working life anyway. A major upgrade is a deliberate, tested event: re-image
from the recipe (sources re-sync, ansible-pull re-applies config, the render
cache rebuilds), or run a migration playbook for a specific hop (e.g. the
bench's Stretch → Trixie). If the fleet ever needs automated major upgrades,
the path is dual-rootfs A/B (ADR 0010, phase-2 revisit).

## Consequences

- Rejected: a single custom update agent (reinvents both tools) and
  ansible-pull doing everything (couples OS and app updates, so a bad OS run
  blocks app fixes and vice versa).
- Secrets stay out of the config repo; per-device files are placed at imaging
  time.
- Jittered timers and deploy keys prevent fleet update storms against GitHub.

## Amendment (2026-12-29): phrame's own updater, not the engine's

The second mechanism is built, but **not with the engine's updater**. That
updater checks out and installs *upstream* ePiframe, which is exactly wrong
here: the engine is a vendored fork carrying a patch series (ADR 0020), and
letting upstream's updater run would replace the fork — and with it every
phrame behaviour built on the patches.

`deploy/device/phrame-update.sh` does the same job against **this**
repository instead: pull the pinned signed revision over SSH with the
read-only deploy key, verify the minisign signature **on the device**, build
the engine from that exact revision, A/B-swap `/opt/phrame/current`, and commit
only behind a health gate — rolling back and blacklisting the release if the
frame does not come up healthy. A forward-only guard refuses to move the frame
to a release older than the one it runs.

ansible-pull keeps its half of the decision unchanged: OS and configuration
only, never the app slot. `vim` is its canary package, so a run can be
confirmed end to end without touching anything the frame depends on.

## Amendment (2026-12-31): the whole release is A/B, and the split is explicit

Two gaps surfaced once the updater had run for a while:

- **The A/B slot held the engine only.** The plugins, the daemon packages,
  the root helpers, the systemd units and the sudoers fragments were copied
  to their final locations beside it, so a rollback moved the engine back
  and left the new release's units, helpers and code in place — a frame
  rolled back to an old engine with new plugins is a combination nobody
  tested.
- **ansible and `setup.sh` overlapped.** The phrame role installed a
  product unit list (one unit, long stale) and an engine-environment
  drop-in naming the upstream `ePiframe.service` — neither the unit nor
  the variable names exist any more, so both wrote files nothing read.

Now `setup.sh` stages **everything the repo ships** into the release slot
(`epiframe/`, `plugins/`, `src/`, `bin/`, `units/`, `sudoers/`, `share/`)
and every stable path — `/opt/phrame/{plugins,src}`, `/usr/local/bin/phrame-*`,
`/etc/systemd/system/phrame-*`, `/etc/sudoers.d/phrame-*`,
`/usr/local/share/phrame/*` — is a symlink through `current`. A rollback
flips the link and the whole release reverts together; the updater reloads
systemd after the flip and restarts the daemons with it. The venv stays
outside the slot: its pins only move forward, and an old engine runs on the
new venv (the one documented exception).

The ownership split is now stated in the playbooks themselves: the repo's
payload belongs to the release slot and the updater; ansible owns only what
no slot can — the OS roles, the pull mechanism and a device's own input
profile. A file with two owners is how two channels drift, so the role's
copies of the units and the sudoers fragment are gone; the sudoers fragments
live with the release they grant rights for (root-owned, linked from
`/etc/sudoers.d`).