# Migration plan: Ansible as the single system-state manager

- Status: **implemented** (ADR 0023; hardware-verification gates below remain
  for the bench frame)
- Scope: migrate the setup steps currently spread across
  `deploy/image/prepare_rootfs.sh`, `deploy/device/setup.sh`,
  `deploy/device/phrame-bootstrap.sh`, `deploy/device/phrame-update.sh` and
  `deploy/apply_fleet_config.py` into the Ansible tree (`deploy/ansible/`),
  use Ansible for **both** image preparation and in-the-field updates, and
  retire the `ansible-pull-phrame` systemd units — the updater invokes
  `ansible-playbook` directly from the already-verified checkout.

## 1. Goals and non-goals

### Goals

1. **One declarative definition of "a configured frame"** — the same roles
   run at image-build time (against a mounted rootfs) and on a running frame,
   so an image and a converged live frame cannot drift.
2. **Ansible on every path that mutates system state**: image preparation,
   first-boot bootstrap, application updates, rollback recovery, and the
   periodic "already up to date" convergence run.
3. **A/B rollback that converges**: when release B fails the health gate and
   the symlink goes back to A, release A's own playbook run re-establishes
   A's known-good system state (units, sudoers, venv pins, OS packages)
   instead of leaving whatever B's run touched behind.
4. **Retire the ansible-pull channel** (timer, service, `pull.sh`): there is
   no second scheduler, no second fetch/verify path, and no chicken-and-egg
   bootstrap problem — the app updater is the only invoker.

### Non-goals (stay as they are)

- **`prepare_boot.py` / `prepare_boot.sh`** — the boot partition half
  (cloud-init `user-data`, `network-config`, the generated `config.txt`
  block). It decrypts age blobs with the build host's keyring identity and
  runs before any rootfs exists; a chroot-path Ansible run adds nothing here.
  It stays a Python engine behind the same `prepare.sh` orchestrator.
  (Revisit only if the boot side ever grows enough logic to justify it.)
- **Signing and verification** — `verify.sh`, `sign-release.sh`, the pinned
  trust anchor at `/etc/phrame/minisign.pub`. Playbooks only ever run from a
  checkout the updater has already verified, so the trust model is unchanged.
- **The transactional update machinery** — tag resolution, fetch, build, the
  health gate, the failed-release blacklist, the forward-only check. These
  are decisions and transactions, not declarative state; they stay in
  `phrame-update.sh`.
- **Secrets handling** — the invariant is untouched: no plaintext secrets in
  any repo, no age identity on frames, Wi-Fi is an imaging-time fact.
- **The engine's own updater** stays off (`check_new_version=0`).

## 2. Current state inventory

What configures a frame today, and where:

| Concern | Today | Target home |
|---|---|---|
| Service user, group, state dirs | `prepare_rootfs.sh` + `setup.sh` + `users` role (three copies) | `users` role (one copy) |
| Base apt packages | `prepare_rootfs.sh` list + `group_vars` list (two lists, already drifted: image has `python3-segno`, `python3-pil`, `fonts-dejavu-core`, `locales`, `ansible-core`; group_vars has `patch`, `fbi`, `vim`) | `base` role, single `phrame_base_packages` + `phrame_provisioning_packages` |
| Locale, timezone | `prepare_rootfs.sh` + `base` role | `base` role |
| SD-card write budget (journald, rsyslog, zram, swapfile) | `prepare_rootfs.sh` + `base` role + `sd-hardening.sh` (three copies) | `tweaks` role |
| Watchdog (`RuntimeWatchdogSec`) | `prepare_rootfs.sh` + `watchdog` role | `watchdog` role |
| Boot trim (mask/disable units) | `prepare_rootfs.sh` only | new `trim` role |
| `console=tty1` panel console | `prepare_rootfs.sh` only | `boot` role (boot-file edit, mode-aware path) |
| Kernel console loglevel sysctl | `prepare_rootfs.sh` only | `tweaks` role |
| `dtparam=i2c_arm=on` fallback | `prepare_rootfs.sh` only | `boot` role (image/`--tail`/`--live` fallback; `prepare_boot.py` owns the generated block otherwise) |
| Bootstrap + provisioning unit install, `phrame.target` default | `prepare_rootfs.sh` only | `base` role (image mode) — idempotent no-op on live frames |
| NetworkManager, Wi-Fi powersave | `network` role only | `network` role |
| Unattended upgrades, logrotate | `updates` role only | `updates` role |
| Application release slot (tarball, `current` symlink, venv, units, sudoers, helpers, share) | `setup.sh` | new `release` role (tag `release`) |
| Per-device input profile | `setup.sh` + `phrame` role | `phrame` role |
| Hostname | `prepare_rootfs.sh` + `apply_fleet_config.py` + `base` role (three copies) | `tweaks` role (`hostnamectl` live, file write offline); fleet applier keeps its own live apply |
| Photo-source reconciliation (config.cfg union) | `apply_fleet_config.py` | stays a Python helper, invoked by the `fleet` role (see §6) |
| ansible-pull fetch/verify/apply loop | `pull.sh` + `ansible-pull-phrame.{service,timer}` | **deleted** — updater invokes `ansible-playbook` |

Key observations that make this migration cheap:

- The `base`/`users`/`network`/`watchdog`/`updates` roles already implement
  most of what `prepare_rootfs.sh` does — the drift is that the shell script
  was kept "hardware-verified" and the roles were never run on a frame.
- The updater already checks out a **verified** repo at a pinned tag; running
  `ansible-playbook` against that checkout is strictly less machinery than
  what `pull.sh` does today (same fetch, same verify, minus a second timer
  and a second clone directory).
- The A/B slot design already confines what a release owns; the `release`
  role just needs to accept "which slot, which tarball" as variables.

## 3. Target architecture

```
build host                                frame
─────────                                 ─────
prepare.sh
 ├─ ansible-playbook site.yml             phrame-update.service (timer)
 │    -e phrame_image_build=true                └─ phrame-update.sh
 │    -e phrame_root=<mounted root>                ├─ fetch + verify.sh   (shell, unchanged)
 │    -e phrame_hostname=...                       ├─ ansible-playbook site.yml   ← OS convergence, every cycle
 └─ prepare_boot.sh (unchanged)                    │    (tags: os, fleet — best-effort, never fails the run)
                                                   ├─ ansible-playbook site.yml --tags release  ← install into slot B
                                                   ├─ health gate (shell, unchanged)
phrame-bootstrap.service (first boot)             └─ on failure: flip back to A,
 └─ phrame-bootstrap.sh                             re-checkout A's tag, re-run
     └─ ansible-playbook site.yml --tags release    playbook against A          ← convergence
```

Single entry point `deploy/ansible/site.yml`, split by **tags**:

| Tag | Roles | Invoked by |
|---|---|---|
| `os` | `base`, `network`, `users`, `watchdog`, `tweaks`, `boot`, `trim`, `updates`, `phrame` | image build; updater every cycle (best-effort); `prepare.sh --live` |
| `release` | `release` (the migrated `setup.sh`) | updater/bootstrap install; rollback convergence; image build seeds nothing (app arrives on first boot, as today) |
| `fleet` | `fleet` (hostname + source reconciliation) | updater/bootstrap every cycle (best-effort) |

### 3.1 Dual-mode design (image build vs live frame)

The one hard technical problem: Ansible's `systemd`, `service` and friends do
not work against an offline chroot. The solution keeps **one** set of tasks:

- **`phrame_root` variable** (default `/`) prefixes every path:
  `dest: "{{ phrame_root }}/etc/sysctl.d/99-phrame.conf"` works both against
  a mounted image and a live frame with no task duplication.
- **`phrame_image_build` boolean** (default `false`) guards only the tasks
  that genuinely cannot run offline, and each gets an image-mode alternative
  written the way `prepare_rootfs.sh` does it today:
  - apt: `command: chroot {{ phrame_root }} apt-get ...` (with the existing
    bind-mount + `resolv.conf` dance in a pre-task file) vs the `apt` module;
  - systemd enable: wants-symlinks under `{{ phrame_root }}/etc/systemd/system/…​.wants`
    vs `ansible.builtin.systemd`;
  - `hostnamectl`, `sysctl -p`, `timedatectl`, service start/restart: skipped
    offline (`when: not phrame_image_build`);
  - unit mask/disable: symlink creation offline vs the module live — the
    `trim` role implements exactly the mask/disable logic `prepare_rootfs.sh`
    has, expressed once.
- Handlers (`daemon-reload`, restarts) are tagged so offline runs skip them
  cleanly (`listen` handlers no-op when nothing restarted; guard with the
  same boolean where needed).

### 3.2 What deletes what

| File | Fate |
|---|---|
| `deploy/ansible/pull.sh` | **deleted** (updater replaces it) |
| `deploy/ansible/roles/phrame/templates/ansible-pull-phrame.{service,timer}.j2` | **deleted**; the `phrame` role keeps only the input-profile task |
| `group_vars`: `phrame_config_repo`, `phrame_config_version` | **deleted** (pull mode is gone; the updater passes its own checkout) |
| `deploy/image/prepare_rootfs.sh` | replaced by the `os` tag run; deleted at the end of phase 2 |
| `deploy/device/setup.sh` | replaced by the `release` role; kept as a thin `ansible-playbook` wrapper for one release cycle for manual invocation, then deleted |
| `deploy/device/sd-hardening.sh` | deleted (its steps live in the `base` role; `prepare_rootfs.sh`'s copies go with it) |
| `deploy/apply_fleet_config.py` | stays as a helper (see §6); the `fleet` role owns *when* it runs |
| `ansible-core` in the image package list | **kept** — now a hard dependency of the updater itself |

The `phrame` role's cleanup task (stop/disable + remove
`ansible-pull-phrame.{service,timer}` if present) ships once in the `os` tag
so any frame that ever ran the old channel self-heals. Live-frame check
confirmed no such unit exists today, so this is belt-and-braces.

## 4. Phase 1 — restructure the playbook (no behaviour change yet)

1. Add `defaults/main.yml`: `phrame_root: /`, `phrame_image_build: false`,
   `phrame_repo_root` (already passed by `pull.sh` today — now by the
   updater), `phrame_release_rev`, `phrame_engine_tarball`.
2. Add the missing steps to existing roles so the roles cover *everything*
   `prepare_rootfs.sh` does:
   - `base`: kernel-console sysctl, the `i2c_arm` dtparam fallback, the
     bootstrap/provisioning unit install and `phrame.target` default link
     (image-mode tasks), unified package lists;
   - new `trim` role: the `TRIM_MASK` / `TRIM_DISABLE` /
     `TRIM_MASK_GENERATED` lists + `console=tty1` panel-console healing, as
     idempotent tasks with offline symlink implementations;
   - `users`: the supplementary-group loop from `setup.sh`
     (`video tty render input gpio i2c`, each `when` the group exists).
3. Unify the package lists in `group_vars`: one `phrame_base_packages`
   (superset of both current lists, minus duplicates) plus
   `phrame_provisioning_packages` (`python3-segno`, `python3-pil`,
   `fonts-dejavu-core` — the ADR 0005 pre-venv exceptions) so image and
   field runs install exactly the same set.
4. Retire the pull mechanism: delete `pull.sh`, the two `.j2` templates and
   the timer tasks; add the cleanup task for the old units; drop the
   `phrame_config_*` group vars.
5. Tag every role invocation path (`tags: [os]` etc.) and verify
   `--syntax-check` + `--list-tags` in CI.

**Exit criterion:** `ansible-playbook site.yml --tags os --check --diff`
passes against a bench frame; a second run reports zero changed (idempotency
on real hardware — the property the whole migration rests on).

## 5. Phase 2 — image preparation via Ansible

1. `prepare.sh` grows an `--image` path: instead of
   `prepare_rootfs.sh`, it runs
   `ansible-playbook -i deploy/ansible/inventory/localhost.ini, site.yml --tags os -e phrame_image_build=true -e phrame_root=<mounted root> -e phrame_hostname=<hostname>`.
   The bind-mount/chroot plumbing moves into a `tasks/image_chroot.yml`
   pre-task file (bind `/dev`, `/proc`, `/sys`, copy `resolv.conf`,
   `dpkg --configure -a`, teardown via `always:` block).
2. The elevation model is unchanged: `prepare.sh` runs as the user, the
   playbook run elevates itself (the wrapper keeps the `sudo` decision at the
   orchestrator, exactly as today — keyring stays in the caller's session for
   the untouched `prepare_boot` half).
3. `--tail` / `--live` map to the same playbook without image vars
   (`--tags os`, `phrame_root=/`), retiring `prepare_rootfs.sh`'s mode
   flags. `--rootfs-only`/`--boot-only` stay as orchestrator-level filters.
4. Update `docs/build-image.md` and `deploy/image/README.md`; adjust the CI
   shellcheck list (the scripts shrink out of it) and `test_layout.py` pins.

**Exit criterion:** a full image built by `prepare.sh`, flashed, boots and
provisions identically to today (hardware verification, as the current
recipe demands); `prepare.sh --live` on the bench frame converges it.

## 6. Phase 3 — the application release as a role

1. New `release` role = migrated `setup.sh`, driven by variables
   (`phrame_release_rev`, `phrame_engine_tarball`, `phrame_repo_root`):
   tarball → `releases/<rev>/`, `PHRAME_RELEASE` marker, `.pth` + `epiframe`
   wrapper, plugins/daemons/vendor trees, stable symlinks through `current`,
   i2c-dev module load, config.cfg seeding + `log_files=` invariant,
   sudoers staging + `visudo -c`, units/binaries/share staging, venv +
   pip.conf + requirements, enablement under `phrame.target`, ownership
   rules (root for `bin`/`units`/`sudoers`, `phrame` for code). All the
   ownership/permission subtleties of `setup.sh` carry over verbatim —
   they are the least testable part of the system and must not be
   reinvented.
2. `phrame-bootstrap.sh` and `phrame-update.sh` call
   `ansible-playbook --tags release` instead of `setup.sh`; `setup.sh`
   becomes a one-release-cycle wrapper (same CLI) that execs the playbook,
   so any hand-run install path keeps working.
3. The `fleet` tag: a small role that (a) sets the hostname from the fleet
   config (via `apply_fleet_config.py --hostname` for now, or the
   `hostname` module reading the same merged yml) and (b) runs
   `apply_fleet_config.py` for the source reconciliation. The Python applier
   **stays** — its comment-preserving INI editing and union semantics are
   unit-tested and Jinja cannot reproduce them without risk; the role only
   takes over orchestration. (Full re-implementation in native Ansible is
   explicitly *not* planned.)

**Exit criterion:** bootstrap install and an A/B update on the bench frame
produce byte-comparable `/opt/phrame` state to the current `setup.sh`
(diff the slot tree), and `--check` runs are clean.

## 7. Phase 4 — updater integration and rollback convergence

Changes to `phrame-update.sh` (the last shell file that grows):

1. **OS convergence every cycle** — after fetch+verify, before the
   app-version check, run `ansible-playbook site.yml --tags os,fleet`
   against the verified checkout. Best-effort (log a warning, never fail the
   run), mirroring today's fleet-config handling. This is what makes
   "consistent system state" true: a frame that misses updates still
   converges its OS the next time it wakes, with no second timer.
2. **Install via the playbook** — `setup.sh` call replaced by
   `--tags release` with the release variables (§6).
3. **Rollback convergence** — on health-gate failure, after the symlink is
   flipped back to A: re-checkout **A's tag** in `REPO_DIR` (the clone is
   full-history, so the tag is there), then re-run
   `ansible-playbook --tags release,os` with
   `phrame_release_dir={{ PREV }}` and a new `converge_only` variable: the
   `release` role skips the tarball/venv-pip steps (A's slot is already
   built and its venv is compatible — pins only move forward, an established
   invariant) and re-asserts the stable symlinks, units, sudoers and OS
   state that B's run may have touched. The frame ends in a state
   *declaratively defined by A's own signed release*, not merely "the old
   symlink".
4. Dry-run: `--dry-run` passes `--check` to the playbook runs.

**Exit criterion:** bench-frame rehearsal of a forced health-gate failure
(touch a unit B ships so it fails) ends with A fully converged and the frame
serving photos again; journal shows the convergence run.

## 8. Phase 5 — cleanup and documentation

1. Delete `prepare_rootfs.sh`, `setup.sh`, `sd-hardening.sh`; remove their
   CI shellcheck entries; update `test_layout.py` pins and any tests that
   grep the scripts (`test_layout.py`, the orchestration tests in
   `test_prepare_boot.py` that pin `prepare.sh` behaviour).
2. Docs: `docs/deploy.md` (the two-channel table becomes one channel with
   three playbook invocations; the "ansible-pull" section is rewritten),
   `docs/architecture.md`, `deploy/ansible/` gets its own README (how to run
   each tag, the dual-mode contract), fleet README untouched.
3. **ADR 0023** — "Ansible is the single system-state manager; the updater
   is its only invoker": supersedes ADR 0004's channel split (the
   "ansible never touches the app slot / updater never rewrites OS config"
   invariant is deliberately retired — the *invoker* boundary replaces the
   *file-ownership* boundary), amends ADR 0012's context. ADRs 0004/0012
   themselves stay as historical records.
4. CI: keep `yamllint` + `ansible-playbook --syntax-check`; add
   `--list-tags` smoke; shellcheck list shrinks to the surviving scripts.

## 9. Trust, security and SD-budget invariants

- **Playbooks run only from verified checkouts.** The updater verifies the
  tag with minisign *before* invoking `ansible-playbook` — identical to what
  `pull.sh` did, minus the second clone. Image-time runs come from the
  operator's own checkout. No new trust path.
- **No secrets anywhere in the playbook tree.** Fleet ymls stay
  secret-free; age decryption stays in `prepare_boot.py` on the build host;
  the `fleet` role reads only non-secret references. The "signed channel
  never rotates passphrases" invariant is untouched.
- **SD write budget.** `ansible-playbook` logs to stdout (journald via the
  unit, which is volatile per ADR 0018); no ansible log files, no
  `callback_whitelist` writing to disk. The playbook must not gain any
  task that writes per-run state to the card (the updater's own logs already
  live in `/run`).
- **Zero W constraints.** ansible-core on the frame is a measured cost
  (playbook startup + task overhead on 512 MB ARMv6). Mitigations: keep the
  role set flat, no `local_action` shells where a module exists, `gather_facts`
  limited to the needed subset, and the convergence run is off the critical
  path (best-effort, timer-driven, frames are mostly off anyway).

## 10. Testing strategy

| Layer | What |
|---|---|
| CI | `yamllint`, `ansible-playbook --syntax-check`, `--list-tags`; shellcheck on surviving scripts; existing unit suite (905 tests) |
| Host | `--check --diff` of the `os` tag against a localhost container running RPiOS-lite-ish base (catches path-prefix regressions); `prepare.sh` orchestration tests re-pointed at the playbook invocation |
| Bench (hardware, as always for the image path) | phase exits above: image build → flash → provision; live convergence; forced rollback convergence |
| Idempotency gate | every phase ends with "run twice, second run `changed=0`" on the bench frame |

Pure logic that is already unit-tested (manifest handling, signing,
`prepare_boot.py`, fleet deep-merge/INI editing) is untouched, so its tests
keep guarding it.

## 11. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Dual-mode path prefix bugs corrupt the build host or miss the image | `phrame_root` defaults to `/`; image mode refuses to start when the rootfs sanity check (`etc/os-release`) fails — the same guard `prepare_rootfs.sh` has; `--check --diff` in CI |
| Offline apt flakiness (chroot DNS, piwheels) | unchanged from today — the same `chroot apt-get` dance, just expressed as a task; retries carried over from the `base` role |
| Rollback convergence runs A's playbook from a re-checked-out tag — a buggy A playbook could make things worse | A is a *released, signed* tag; worst case equals today's rollback (symlink flip) because convergence is additive to the already-flipped state; the run is logged and the frame stays on A either way |
| ansible-core version drift between image, CI and `pip`-installed tooling | image pins ansible-core from apt; CI uses the same major version floor; no ansible collections beyond `ansible.builtin` |
| Migration churn breaks the running frame mid-flight | phases are independently shippable releases; the old scripts keep working until their phase's exit criterion passes; each phase rides a signed tag like any other release |
| Losing the "hardware-verified, not host-tested" comfort of the shell recipe | the phase-2 exit criterion *is* a hardware verification; the recipe's comments (console=tty1 history, zram generator quirk, TRIM lists) migrate into role comments verbatim — they are hard-won knowledge |

## 12. Sequencing summary

1. **Phase 1** — playbook restructure + pull-mechanism removal (role coverage
   complete, idempotency proven on bench).
2. **Phase 2** — image preparation via the `os` tag; `prepare_rootfs.sh`
   deleted; hardware-verified image build.
3. **Phase 3** — `release` role (migrated `setup.sh`), bootstrap/updater
   call the playbook, `fleet` tag wraps the applier.
4. **Phase 4** — updater integration: per-cycle convergence, install via
   playbook, rollback convergence against A.
5. **Phase 5** — cleanup, docs, ADR 0023, CI updates.

Phases 1–2 and 3–4 can be shipped as separate signed releases; phase 5 rides
whichever lands last. Each phase leaves the fleet in a working state — the
old shell paths remain available until their replacement is proven on the
bench frame, in the project's established "hardware-verified before retired"
order.