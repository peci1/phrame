# 0023 — Ansible is the single system-state manager; the updater is its only invoker

- Status: Accepted (2027-01-01)
- Amends: 0004 (channel split), 0012 (update mechanism)
- Plan: `docs/ansible-migration-plan.md`

## Context

ADR 0004 split the frame into two channels with an ownership boundary:
`ansible-pull` owned the OS and configuration, the application updater owned
the app slot, and neither touched the other's files. In practice the split
never held:

- the `ansible-pull` channel was never bootstrapped — its units were installed
  only by the playbook they were supposed to run, so it never ran on any frame
  (confirmed on the live frame: zero `ansible-pull*` unit files);
- the image recipe (`prepare_rootfs.sh`) and `setup.sh` duplicated — and had
  already drifted from — what the roles did: three copies of the user/SD-budget
  logic, two package lists, three hostname paths;
- A/B rollback left the frame in an *undetermined* state: the symlink flipped
  back to release A, but whatever B's run touched (units, sudoers, OS config)
  stayed behind.

## Decision

**Ansible is the single declarative definition of "a configured frame", and
`phrame-update.sh` is its only invoker.** The updater already verifies the
checkout with minisign before running anything; running `ansible-playbook`
against that verified checkout is strictly less machinery than a second timer
and a second clone directory.

Concretely:

1. **One playbook, three tag groups** (`deploy/ansible/site.yml`):
   - `os` — `base`, `network`, `users`, `watchdog`, `tweaks`, `boot`,
     `trim`, `updates`, `phrame` (`tweaks`, `boot` and `trim` also carry
     the `tail` tag, so `prepare_rootfs.sh --tail/--live` runs those three);
   - `release` — the migrated `setup.sh` (the A/B slot: engine, plugins,
     daemons, units, sudoers, helpers, share);
   - `fleet` — hostname + source reconciliation via
     `deploy/apply_fleet_config.py` (kept as a Python helper: its
     comment-preserving INI editing is unit-tested).
2. **Dual mode**: every path is prefixed with `phrame_root`; the boolean
   `phrame_image_build` guards only the tasks that cannot run in an offline
   chroot (apt, systemd, hostnamectl, and the user-database modules, which
   would otherwise edit the build host's users), each with a file-level
   equivalent. The same roles build an image and converge a running frame —
   an image and a converged frame cannot drift.
3. **The updater invokes the playbook** on every cycle: `--tags os`
   (best-effort convergence, never fails the run), `--tags release` (the
   install), `--tags fleet` (the config apply).
4. **Rollback converges**: on health-gate failure, after the symlink flips
   back to A, the updater re-checks out A's tag and re-runs the playbook with
   `phrame_converge_only=true` against A's slot — the frame lands in the
   state A's own signed release defines, not merely "the old symlink".
5. **The ansible-pull channel is retired**: `pull.sh`, the
   `ansible-pull-phrame.{service,timer}` templates and the `phrame_config_*`
   group vars are deleted; the `phrame` role removes the old units from any
   frame that ever had them.
6. **`prepare_rootfs.sh` and `setup.sh` stay as thin wrappers** around the
   playbook (the user's amendment to the plan: an easy way to run one part of
   the preparation by hand). `sd-hardening.sh` is deleted — its steps live in
   the `base` role.

## What replaces the file-ownership boundary

ADR 0004's invariant — "ansible never touches the app slot, the updater never
rewrites OS config" — is **deliberately retired**. The *invoker* boundary
replaces the *file-ownership* boundary: everything on a frame is declared by
the playbook tree of the signed release that is installed, and only the
updater (or the build host's wrapper) runs it. A file with two owners is how
two channels drift; now there is one owner, the playbook.

## Consequences

- Positive: one definition of system state; image and field runs converge on
  the same code path; rollback converges; the chicken-and-egg bootstrap
  problem disappears; `vim` remains the canary package for the OS channel.
- Negative: `ansible-core` becomes a hard dependency of every frame (it is a
  measured cost on a 512 MB ARMv6 — playbook startup + task overhead per
  cycle); the playbook tree is now load-bearing and must stay idempotent
  ("run twice, second run `changed=0`" is the gate every phase ends with).
- Neutral: signing, verification and the pinned trust anchor are unchanged —
  playbooks run only from verified checkouts. Secrets handling is unchanged:
  the fleet repo holds no secrets, age decryption stays in
  `prepare_boot.py` on the build host, Wi-Fi is an imaging-time fact.
- ADRs 0004 and 0012 stay as historical records; their channel-split
  language is superseded by this ADR.

## Amendment (2027-01): OS convergence is once per release, not every cycle

Point 3 above has the updater invoke `--tags os` on every cycle. On the bench
frame's hardware a full convergence took ~35 minutes the first time -- two
causes were found and fixed along the way: the device-file `src:` templates
resolved the checkout one directory level short (every convergence *failed*,
so nothing was ever marked converged and every cycle paid the full run), and
ansible staged its per-task module files on the SD card (now tmpfs:
`ansible_remote_tmp` in the inventory, `ANSIBLE_LOCAL_TEMP` in the units).
With those fixed, a steady-state convergence costs 2-4 minutes.

The six-hour timer still must not pay that for a playbook that changes
nothing. The updater records the release it converged on
(`/var/lib/phrame/updater/os-converged`) and skips the `--tags os` run when
the target release already matches: a new tag re-converges, a failed run
leaves no marker and retries, and removing the marker forces one.
`--tags release` and `--tags fleet` are unchanged (the install runs only on a
new release anyway; the fleet apply is cheap and independent -- and a
config-only change reaches frames without a new app tag through the fleet
channel). The per-cycle cost concern in the consequences above is reduced
accordingly.