# Deploying and updating frames

The frames are **off most of the time** and have no keyboard, so everything is
**pull-based** and unattended (ADR 0004, ADR 0023). There is one scheduler --
`phrame-update.timer` -- and three signed release channels, all applied by
`phrame-update.sh` from the verified checkout:

| Tag group | Mechanism | Covers |
|---|---|---|
| `os` | Ansible playbook, once per release (marker-guarded, best-effort) | packages, units, users, network, watchdog, SD budget, unattended upgrades |
| `release` | Ansible playbook (`release` role) | engine + plugins + daemons + units + sudoers, A/B with a health gate |
| `fleet` | Ansible playbook (`fleet` role) -> `apply_fleet_config.py` | hostname, centrally managed sources |

The playbook is the single system-state manager (ADR 0023): the same roles
configure a mounted image on the build host and a running frame, so an image
and a converged frame cannot drift. There is no second timer, no second clone
directory -- the retired `ansible-pull-phrame` units are removed by the `phrame`
role if any frame ever had them.

The application channel does **not** use the engine's own updater: that tracks
upstream ePiframe releases, which would replace the phrame fork. Instead
`deploy/device/phrame-update.sh` pulls the pinned signed revision of **this
repository**, verifies it, syncs the engine submodule to the revision's pin,
builds from it and A/B-swaps it. The engine's `check_new_version` stays off so
the upstream offer never appears in the WebUI.

> **Status.** The application channel and the fleet configuration are written
> and unit-tested on the host; the Ansible migration (ADR 0023) is syntax- and
> unit-verified; its bench-frame verification (image build, live convergence,
> rollback convergence) is the **hardware verification** step.

## Configuration management: the Ansible playbook

`deploy/ansible/site.yml` is the single entry point; the roles
(`deploy/ansible/roles/`): `base`, `network`, `users`, `watchdog`, `tweaks`,
`boot`, `trim`, `updates`, `phrame`, `release`, `fleet`. They are idempotent -- a
frame that is already correct changes nothing. See `deploy/ansible/README.md`
for the dual-mode contract (image build vs live frame) and the tag groups.

Who runs it:

- **at image time**: `deploy/image/prepare_rootfs.sh` (a thin wrapper) runs
  `--tags os` with `phrame_image_build=true` against the mounted root;
- **on the frame**: `phrame-update.sh` runs `--tags os` (best-effort,
  before the application check) **once per release** -- a marker file records
  the converged version, so a steady-state cycle skips it instead of paying
  2-4 minutes of idempotent no-ops on the slow SD (a new tag re-converges; a
  failed run retries; removing the marker forces one) -- plus `--tags release`
  for the install and `--tags fleet` for the config apply, all from the
  verified checkout;
- **on rollback**: after the health gate flips the symlink back, the updater
  re-checks out A's tag and re-runs the playbook with
  `phrame_converge_only=true` against A's slot, so the frame lands in the
  state A's own signed release defines.

### Cutting a release

```sh
python3 deploy/signing/make-manifest.py --config-version v1.2.3
deploy/signing/sign-release.sh -x MANIFEST.minisig MANIFEST.json
#   ^ signs with the fleet secret key from the system keyring (never committed,
#     never a loose file); see deploy/signing/README.md for the key setup.
git add MANIFEST.json MANIFEST.minisig && git commit && git tag v1.2.3 && git push --tags
```

The application channel needs no version bump anywhere: the newest signed
`v*` tag is the newest release.

### Release signing: the trust anchor

`deploy/signing/verify.sh` verifies every release, but *which* public key it
trusts is resolved in order:

1. `$PHRAME_MINISIGN_PUB` -- an operator override;
2. `/etc/phrame/minisign.pub` -- the key **pinned at imaging time**:
   `fleet.yml`'s `signing.minisign_pub` (a public key, safe to commit) is
   baked into the boot `user-data` by `deploy/image/prepare_boot.py`;
3. `deploy/signing/minisign.pub` -- the copy shipped in the code repository.

The in-repo key is only the **upstream default**: it lives in the very repo
being verified, so it protects against corruption but not against anyone who
can push. The pinned copy (2) is the real anchor -- trust is provisioned
outside the channel it verifies, and the failure mode stays fail-safe (no key
→ verification fails → nothing is applied).

**Forks:** a third party signs their own releases with their own minisign key
and puts *their* public key in *their* `fleet.yml` -- they never edit
`deploy/signing/minisign.pub` in the code tree, so their fork stays
diffable against upstream. A fork that forgets to swap the key simply fails
verification: annoying, never dangerous.

**The secret half** never lives on the build host as a loose file: it is
stored in the system keyring (`secret-tool`, items `fleet-minisign-sec` and
`fleet-minisign-pass`) and `deploy/signing/sign-release.sh` looks it up at
signing time -- headless builds fall back to `PHRAME_MINISIGN_SEC` /
`PHRAME_MINISIGN_PASS`. Setup and migration: `deploy/signing/README.md`.

## Application updates: A/B with a health gate

`deploy/device/phrame-update.sh` (run by `phrame-update.service` on
`phrame-update.timer`: `OnBootSec=10min`, `OnUnitActiveSec=6h`, jittered +
`Persistent`) does one update cycle:

1. **Resolve** the target: `PHRAME_CONFIG_VERSION` (default `latest`, the newest
   signed `v*` tag) or a pinned tag.
2. **Fetch + verify**: clone/fetch this repository, check out the tag, and run
   `deploy/signing/verify.sh` (minisign; the trusted public key is pinned on
   the device at imaging time, not taken from the checked-out repo -- see
   "Release signing: the trust anchor" below). An unverified or
   unsigned revision is never applied.
3. **Fleet config (a second, independent channel)**: the fleet-config repository
   (`PHRAME_FLEET_REPO`, default `phrame-fleet-config`) is pulled the same way
   -- newest signed `v*` tag (or `PHRAME_FLEET_VERSION`), checked out to
   `/var/lib/phrame/updater/fleet`, verified with **this release's**
   `verify.sh` (same pinned trust anchor) and applied with
   `deploy/apply_fleet_config.py --fleet-dir`. It runs on *every* cycle,
   including the already-current and rollback paths below, so a config-only
   change (a new Drive folder, a new frame) lands without a new app tag. A
   fleet-config problem is logged but never fails or rolls back the run.
4. **Skip if current**: the installed release's marker (`PHRAME_RELEASE`: version
   + commit) is compared with the target; a release that failed the health gate
   once is blacklisted (`/var/lib/phrame/updater/failed`) and never retried.
5. **Forward-only**: the target commit must be a descendant of the installed
   commit, so a stale or replayed tag can never downgrade a frame.
6. **Build + install**: `deploy/build-engine.sh` packs the engine submodule at
   the commit that revision pins; the playbook's `release` role installs it into
   a fresh `/opt/phrame/releases/<rev>` slot and restarts the services. The role
   switches the `current` symlink **last** -- after the slot is fully staged
   (engine, plugins, units, helpers, sudoers) -- so a playbook failure anywhere
   in the middle leaves `current` on the previous slot and the next boot is
   unaffected.
7. **Health gate**: the update only **commits** once the frame is healthy within
   `PHRAME_HEALTH_WINDOW` (engine active, the web API answering, `fim` alive when
   the fim display is on); otherwise the previous symlink is restored, the failed
   release is blacklisted and the frame keeps running the old version (FR-13).
8. **Failed install**: if the playbook aborts mid-run, the updater restores the
   previous slot (when it is complete) and reloads systemd -- the failed
   release is *not* blacklisted, since install failures are often transient
   (pip network, full disk) and the next cycle retries against a frame still
   healthy on the old slot. With no complete previous slot (fresh install) the
   default target falls back to `multi-user.target`, so the next boot at least
   comes up as a maintenance boot instead of a dangling target chain.

A frame that was off catches up on its next boot (the timer is `Persistent`), and
the jitter keeps a fleet from stampeding GitHub.

The ordering hook that lets the phrame ordering plugin drive selection (the
`0008-ordering-hook` change on the engine fork's `phrame` branch, ADR 0014)
is part of the application artifact and ships with it.

## Fleet configuration: per-device sources, hostname, Wi-Fi (imaging-time)

Each frame's identity and its photo sources are configuration **in a separate
repository** (`phrame-fleet-config`), checked out (gitignored) at
`deploy/fleet/` next to the applier: the applier ships with the code
repository, the configuration data does not. The fleet repository is also a
**signed release channel of its own**: every change that should reach running
frames is cut as a signed `v*` tag, which `phrame-update.sh` / `phrame-
bootstrap.sh` pull, verify with the same signing infrastructure (same pinned
trust anchor, same `verify.sh`) and apply -- independently of application
releases.

```
deploy/
  apply_fleet_config.py        # the applier, run by the update + bootstrap
  image/prepare_boot.py        # imaging-time: fleet + device yml -> boot user-data
  fleet/                       # the phrame-fleet-config checkout (gitignored)
    fleet.yml                  # fleet-wide defaults (sources, owner SSH keys,
                               #   signing.minisign_pub: the pinned trust anchor)
    devices/<hostname>.yml     # one file per frame: hostname, SSH keys, Wi-Fi,
                               #   extra Drive folders
    secrets/                   # age-encrypted blobs: drive_key.json.age,
                               #   wifi-<network>.psk.age (README.md: how to
                               #   create and update them)
    MANIFEST.json(.minisig)    # the signed release descriptor, per tag
```

- A frame is identified by its **hostname**; `fleet.yml` applies to every frame,
  `devices/<hostname>.yml` overrides/adds for that one.
- **Sources** are reconciled into the engine's `config.cfg`. Centrally managed
  Drive folders are **unioned** with what is already configured, so a folder the
  user added in the WebUI is never removed by a fleet push.
- **No plaintext secrets in the repo**: the Drive service-account key and any
  Wi-Fi passphrase are age-encrypted blobs in the fleet repo's `secrets/`,
  decrypted only on the build host at imaging time and placed on the device
  (by the generated `user-data` / `network-config`, see `docs/build-image.md`);
  the yml files reference the Drive key by path (`sources.drive.key_file`).
  The applier never touches Wi-Fi: the network is a provisioning-time fact
  (the boot partition's `network-config`, consumed once by cloud-init), so a
  signed release can never rotate a passphrase -- changing the Wi-Fi of a
  running frame means re-imaging or SSH access.
- **Adding a frame**: copy `devices/phrame-fd44bf.yml` to `<its-hostname>.yml`,
  set its `hostname` and Drive folders, commit and cut a signed release.
- **Pushing a source to some/all frames**: add the folder id to `fleet.yml`
  (all frames) or to the relevant device file(s) (some frames), commit, tag.

### Cutting a fleet-config release

The release flow is the code repo's, reused end to end (`deploy/signing/`
README): generate the manifest with the fleet checkout as the described
repository, sign it with the fleet secret key, commit both and tag:

```sh
python3 deploy/signing/make-manifest.py --repo-dir deploy/fleet --config-version v1.0.1
deploy/signing/sign-release.sh -x deploy/fleet/MANIFEST.minisig deploy/fleet/MANIFEST.json
git -C deploy/fleet add MANIFEST.json MANIFEST.minisig <changed files> \
    && git -C deploy/fleet commit -m "config release v1.0.1" \
    && git -C deploy/fleet tag v1.0.1 && git -C deploy/fleet push --tags
```

Frames pick the newest signed `v*` tag up on their next update cycle (or pin
`PHRAME_FLEET_VERSION`); an unsigned or mismatched tag is never applied -- the
failure is logged and the cycle continues.

Screen resolution and the other panel settings are the same for every frame and
live in the engine's shipped `config.cfg`, not in the fleet files.

## How frames pull the repos: no credentials

Both repositories (the code repo and the fleet-config repo) are **public**, so
`phrame-update.sh` / `phrame-bootstrap.sh` pull them **anonymously over HTTPS**.
No deploy key, token or other credential lives on a frame -- there is nothing
to place at imaging time, nothing to revoke, and nothing to rotate. Integrity
does not come from repo access control but from the minisign signature each
release carries, verified against the trust anchor pinned at imaging time (see
"Release signing: the trust anchor" above).

Running your own releases (a fork) needs no code-repo edit either: point the
frames at your forks in the fleet config's `repos:` section --

```yaml
# fleet.yml (or one device yml to hold a single frame back)
repos:
  config_repo: https://github.com/you/phrame.git   # -> PHRAME_CONFIG_REPO
  config_version: latest                           # -> PHRAME_CONFIG_VERSION
  fleet_repo: https://github.com/you/phrame-fleet-config.git  # -> PHRAME_FLEET_REPO
  fleet_version: latest                            # -> PHRAME_FLEET_VERSION
```

-- and `prepare_boot.py` bakes a systemd drop-in
(`/etc/systemd/system/phrame-{update,bootstrap}.service.d/10-fleet-repos.conf`)
into the boot `user-data`, so the pin is set once, at imaging time, and
survives later releases. Put your own minisign public key in your fleet config
too -- the in-repo `minisign.pub` stays upstream's, so the fork stays diffable.

## OS updates

`unattended-upgrades` applies security updates; a reboot happens inside the
maintenance window (`phrame_reboot_window`, default 02:00-05:00). The reboot
after an application update is what commits it. The hardware watchdog reboots a
hung frame independently.

## Bringing up a frame

There is no in-place migration (ADR 0012 amendment). A frame is brought up by
**flashing a fresh microSD**: build the image -- the only secret placed at
imaging time is the Drive key, inside the generated `user-data` (the repos are
public, so no other credential goes on the card) -- and the first boot enrols
the frame with `phrame-bootstrap.sh`, after which it pulls this repository
through the signed channel. The retired root-run updater and its one-shot
migration playbook are gone from the repository; a freshly flashed frame never
receives them.

## Verifying a frame is healthy

- the web UI (LAN) shows the frame online with its sync/render state;
- the health endpoint reports engine/index/display/disk status;
- a frame that fails its post-update heartbeat rolls back on its own and shows
  the failure in the UI.

See `docs/operations.md` for day-2 operations.