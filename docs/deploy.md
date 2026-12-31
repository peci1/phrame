# Deploying and updating frames

The frames are **off most of the time** and have no keyboard, so everything is
**pull-based** and unattended (ADR 0004). Two independent update channels, each
doing one job:

| Channel | Mechanism | Covers |
|---|---|---|
| OS + config | `ansible-pull` on a timer | packages, units, users, network, watchdog |
| Application + fleet config | `phrame-update.sh` on a timer | engine + plugins (A/B with rollback), hostname, Wi-Fi, centrally managed sources |

Neither channel touches the other's slot: ansible never moves the application,
the application updater never rewrites OS config.

The application channel does **not** use the engine's own updater: that tracks
upstream ePiframe releases, which would replace the phrame fork. Instead
`deploy/device/phrame-update.sh` pulls the pinned signed revision of **this
repository**, verifies it, syncs the engine submodule to the revision's pin,
builds from it and A/B-swaps it. The engine's `check_new_version` stays off so
the upstream offer never appears in the WebUI.

> **Status.** The application channel and the fleet configuration are written
> and unit-tested on the host; the first end-to-end run (a frame pulling a new
> signed tag, swapping and health-gating it) is the **bench-fleet verification**
> step. The ansible-pull channel is syntax-verified; its runtime bootstrap on a
> frame is a separate follow-up.

## Configuration management: ansible-pull

`deploy/ansible/pull.sh` is the entry point, run by
`ansible-pull-phrame.service` + `.timer` (installed by the `phrame` role):

- the timer is `Persistent=true` with `RandomizedDelaySec`, so a frame that was
  off catches up on its next boot and a fleet does not stampede GitHub;
- pull.sh fetches the **pinned** config revision, verifies its signature with
  `deploy/signing/verify.sh`, and only then runs `site.yml` against localhost;
- a failed or unsigned verification exits non-zero and the timer simply retries
  later -- an unverified config is never applied.

The roles (`deploy/ansible/roles/`): `base`, `network`, `users`, `watchdog`,
`phrame`, `updates`. They are idempotent -- a frame that is already correct
changes nothing. See `deploy/ansible/site.yml`.

### Cutting a config release

```sh
python3 deploy/signing/make-manifest.py --config-version v1.2.3
minisign -Sm MANIFEST.json -x MANIFEST.minisig   # fleet secret key (never committed)
git add MANIFEST.json MANIFEST.minisig && git commit && git tag v1.2.3 && git push --tags
```

Frames track `phrame_config_version` (group_vars); bump it to roll out.

## Application updates: A/B with a health gate

`deploy/device/phrame-update.sh` (run by `phrame-update.service` on
`phrame-update.timer`: `OnBootSec=10min`, `OnUnitActiveSec=6h`, jittered +
`Persistent`) does one update cycle:

1. **Resolve** the target: `PHRAME_CONFIG_VERSION` (default `latest`, the newest
   signed `v*` tag) or a pinned tag.
2. **Fetch + verify**: clone/fetch this repository, check out the tag, and run
   `deploy/signing/verify.sh` (minisign, public key committed). An unverified or
   unsigned revision is never applied.
3. **Skip if current**: the installed release's marker (`PHRAME_RELEASE`: version
   + commit) is compared with the target; a release that failed the health gate
   once is blacklisted (`/var/lib/phrame/updater/failed`) and never retried.
4. **Forward-only**: the target commit must be a descendant of the installed
   commit, so a stale or replayed tag can never downgrade a frame.
5. **Build + install**: `deploy/build-engine.sh` packs the engine submodule at
   the commit that revision pins; `deploy/device/setup.sh` installs it into a
   fresh `/opt/phrame/releases/<rev>` slot, switches the `current` symlink and
   restarts the services.
6. **Health gate**: the update only **commits** once the frame is healthy within
   `PHRAME_HEALTH_WINDOW` (engine active, the web API answering, `fim` alive when
   the fim display is on); otherwise the previous symlink is restored, the failed
   release is blacklisted and the frame keeps running the old version (FR-13).
7. **Fleet config**: after a committed update, `deploy/fleet/apply_fleet_config.py`
   applies this revision's hostname / Wi-Fi / source configuration (below). A
   fleet-config problem is logged but never rolls back a good application update.

A frame that was off catches up on its next boot (the timer is `Persistent`), and
the jitter keeps a fleet from stampeding GitHub.

The ordering hook that lets the phrame ordering plugin drive selection (the
`0008-ordering-hook` change on the engine fork's `phrame` branch, ADR 0014)
is part of the application artifact and ships with it.

## Fleet configuration: per-device sources, hostname, Wi-Fi

Each frame's identity and its photo sources are configuration **in this
repository**, so they reach a frame through the same signed update channel -- no
device interaction, no per-frame SSH:

```
deploy/fleet/
  fleet.yml                    # fleet-wide defaults (shared sources, Drive key path)
  devices/<hostname>.yml       # one file per frame: hostname, Wi-Fi, extra Drive folders
  apply_fleet_config.py        # the applier, run by the update + bootstrap
```

- A frame is identified by its **hostname**; `fleet.yml` applies to every frame,
  `devices/<hostname>.yml` overrides/adds for that one.
- **Sources** are reconciled into the engine's `config.cfg`. Centrally managed
  Drive folders are **unioned** with what is already configured, so a folder the
  user added in the WebUI is never removed by a fleet push.
- **No secrets in the repo**: the Drive service-account key and any Wi-Fi
  passphrase are placed on the device at imaging time and referenced by path
  (`sources.drive.key_file`, `wifi.psk_file`). The Wi-Fi step never touches a
  working connection when no passphrase file is present.
- **Adding a frame**: copy `devices/phrame-fd44bf.yml` to `<its-hostname>.yml`,
  set its `hostname` and Drive folders, commit and cut a signed release.
- **Pushing a source to some/all frames**: add the folder id to `fleet.yml`
  (all frames) or to the relevant device file(s) (some frames), commit, tag.

Screen resolution and the other panel settings are the same for every frame and
live in the engine's shipped `config.cfg`, not in the fleet files.

## Granting a frame read access to the (private) config repo

The config repo is **private**, so a frame cannot pull it anonymously -- the
updater and the bootstrap need read access, or no update (app *or* fleet config)
can ever arrive. The clean way for a headless device is a **read-only SSH deploy
key**:

1. Generate a key pair. One key for the whole fleet is enough -- the repo holds
   no secrets (the Drive key and Wi-Fi passphrase are referenced by path, never
   stored), so read access to it is low-risk:

   ```sh
   ssh-keygen -t ed25519 -N "" -f phrame_deploy -C "phrame fleet (read-only)"
   ```

2. Add `phrame_deploy.pub` to GitHub -> the repo -> **Settings -> Deploy keys**,
   leaving **"Allow write access" unchecked** (read-only).

3. Place the private key on each frame at `/etc/phrame/deploy_key` (mode 0600,
   owned by root) -- via cloud-init `write_files` at imaging time, or by hand:

   ```sh
   sudo install -D -m 0600 -o root -g root phrame_deploy /etc/phrame/deploy_key
   ```

4. Nothing else: `phrame-update.sh` / `phrame-bootstrap.sh` pull from
   `git@github.com:peci1/phrame.git` and pick the key up automatically
   (`GIT_SSH_COMMAND`, `StrictHostKeyChecking=accept-new`).

Revoke a frame by removing its deploy key; rotate by adding a new key pair,
placing it, then removing the old one.

Alternatives: a fine-grained **read-only PAT** in the device's git credential
store (if you prefer HTTPS), or making the repo **public** (then no credentials
are needed -- but hostnames, Wi-Fi SSIDs and Drive folder ids become public).

## OS updates

`unattended-upgrades` applies security updates; a reboot happens inside the
maintenance window (`phrame_reboot_window`, default 02:00-05:00). The reboot
after an application update is what commits it. The hardware watchdog reboots a
hung frame independently.

## Bringing up a frame

There is no in-place migration (ADR 0012 amendment). A frame is brought up by
**flashing a fresh microSD**: build the image, place the deploy key and the
Drive key at imaging time, and the first boot enrols the frame with
`phrame-bootstrap.sh`, after which it pulls this repository through the signed
channel. The retired root-run updater and its one-shot migration playbook are
gone from the repository; a freshly flashed frame never receives them.

## Verifying a frame is healthy

- the web UI (LAN) shows the frame online with its sync/render state;
- the health endpoint reports engine/index/display/disk status;
- a frame that fails its post-update heartbeat rolls back on its own and shows
  the failure in the UI.

See `docs/operations.md` for day-2 operations.