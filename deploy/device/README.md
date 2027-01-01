# Production deployment of the phrame stack

Everything needed to install the phrame application on a frame in production
form: the engine, the plugins, the input/power daemons, the configuration,
the systemd units and the sudoers rule. Runs on **RPi OS Lite (Trixie)** —
the armv6 ImageMagick, FreeType and Python wheels all come from apt/piwheels,
so nothing is built from source on the frame (the old Stretch bench needed
source builds; that is retired).

## What gets installed, and where

`deploy/device/setup.sh` (run on the device, as root; since ADR 0023 a thin
wrapper around the playbook's `release` role — its CLI is unchanged) installs:

| Path | What |
|---|---|
| `/opt/phrame/releases/<rev>/` | one release: everything the install takes from the repo -- `epiframe/` (the engine source tree), `plugins/`, `src/`, `bin/` (the root helpers), `units/`, `sudoers/`, `share/` |
| `/opt/phrame/current` | symlink to the active release (the A/B slot phrame's updater swaps — the engine's own updater is not used, ADR 0004) |
| `/opt/phrame/venv` | the Python venv (engine deps + the `epiframe` command); deliberately outside the slot -- a rollback keeps the new venv, and the pins only move forward |
| `/var/lib/phrame/config` | `config.cfg` |
| `/var/lib/phrame/data` | engine state: index, render cache (`data/preconvert`), display file |

Every stable path the units, wrappers and docs name is a **symlink through the
A/B slot**, so a rollback reverts the units, helpers, plugins and daemon code
together with the engine -- nothing the repo ships is left behind on a
rolled-back frame:

| Stable path | Points at |
|---|---|
| `/opt/phrame/plugins` | `current/plugins` -- the `phrame_*` plugin tree |
| `/opt/phrame/src` | `current/src` -- the `input`/`power`/`smb`/`provision`/`webui` daemon packages, plus a `plugins` symlink to the plugins path |
| `/usr/local/bin/phrame-{ap,ap-cancel,wifi,smb,fim.sh,provision.sh,update.sh}` | `current/bin/...` (root-owned: sudo executes them) |
| `/etc/systemd/system/phrame-{target,engine.service,preconvert.service,input.service,power.service,webui.service,fim.service,provision.service,update.service,update.timer}` | `current/units/...` |
| `/etc/sudoers.d/phrame-{display,power,ap,wifi,smb}` | `current/sudoers/...` (root-owned: sudo includes them) |
| `/usr/local/share/phrame/{welcome.jpg,Lat2-VGA14.psf.gz}` | `current/share/...` |

The daemons see only `/opt/phrame/src` on their path (a `path.conf` drop-in
supplies it), so the plugins the web UI shares with the engine are **linked** into
that folder rather than copied into it twice. `test/manual/check-import-paths.sh`
rebuilds that layout and imports every shipped module under it — a unit test
cannot do this, because pytest puts the repository root on `sys.path` and hides
any break.

The engine runs from its **source tree**, not a wheel: `config/paths.py`
resolves the WebUI `templates/` and `static/` as the parent of `src/` (the
tree root), which a wheel install cannot do. The venv puts
`/opt/phrame/current/epiframe/src` on `sys.path` via a `.pth`, so the tree
follows the `current` A/B symlink.

## Deploying (from the repo root)

```bash
# 1. the engine tree (the vendor/epiframe submodule; ADR 0020)
deploy/build-engine.sh

# 2. stage the deploy artifacts + the plugin/daemon sources on the device
tar czf /tmp/phrame-deploy.tar.gz \
    --exclude='__pycache__' --exclude='*.pyc' \
    deploy/device plugins input power smb
scp /tmp/phrame-deploy.tar.gz pi@<frame>:/tmp/
ssh pi@<frame> 'sudo mkdir -p /opt/phrame-src \
    && sudo tar xzf /tmp/phrame-deploy.tar.gz -C /opt/phrame-src'

# 3. install (idempotent; re-running changes nothing)
ssh pi@<frame> 'sudo /opt/phrame-src/deploy/device/setup.sh \
    --engine-tarball /opt/phrame-src/deploy/device/dist/epiframe-src.tar.gz'
```

`setup.sh` (the playbook's `release` role) is idempotent and safe to re-run.
It creates the `phrame` user, the venv (deps from piwheels —
`deploy/device/pip.conf`), extracts the engine,
installs the plugins/daemons/config/units/sudoers, makes the photo source
read-only for `phrame`, and enables + starts the services. `--no-start`
installs without starting; `--no-daemons` skips the input/power units.

## The services

- **`phrame-engine.service`** — indexes the sources, picks a photo (the
  `phrame_ordering` plugin drives the selection through the engine's
  `select_photo` hook), links the ready pre-converted file into place and
  shows it with `fbi`; the WebUI/REST API listens on the LAN (port 8080).
  `Type=notify` + `WatchdogSec=120`: a hung photo change is restarted.
- **`phrame-preconvert.service`** — the pre-convert watcher, as its own
  nice'd service so a conversion never competes with a photo change. The
  engine's copy is off (`in_service=0` in the plugin config). It converts
  newest-first, so recent photos appear within a minute of a fresh install
  and the cache fills over the following hours.
- **`phrame-input.service`** — the touch/button daemon (reads
  `/etc/phrame/profile.yaml`; this frame uses the touch screen).
- **`phrame-power.service`** — the power switch: debounced, held, graceful
  `systemctl poweroff` through the narrow sudoers rule.

## sudoers

`deploy/device/sudoers.d/` holds one fragment per functionality, installed to
`/etc/sudoers.d/` (mode 0440) by `setup.sh`; every grant goes through `sudo -n`
(never asks, never a password):

| Fragment | Grants |
|---|---|
| `phrame-display` | `fbi` + `pkill -KILL -x fbi` (the engine drives fbi, which must take over the console as root) |
| `phrame-power` | `systemctl poweroff` (the power daemon) |
| `phrame-ap` | `/usr/local/bin/phrame-ap` + `/usr/local/bin/phrame-ap-cancel` (a press of the Wifi key -- short or long -- toggles the access point: up, or back to playback) |
| `phrame-wifi` | `/usr/local/bin/phrame-wifi` (the phone UI's Wi-Fi tab; the passphrase arrives on stdin) |
| `phrame-smb` | `/usr/local/bin/phrame-smb` (the Sources tab adds/removes a read-only NAS share) |

The WebUI's reboot/update buttons need further rules (`systemctl reboot`, the
updater unit) — added by the full-deployment step, not here.

## Verifying a frame

```bash
ssh pi@<frame> 'systemctl status phrame-engine phrame-preconvert'
ssh pi@<frame> 'journalctl -u phrame-engine -n 50'
# the WebUI: http://<frame>.local:8080 (create the admin account on first run)
```

The display shows photos from the configured local source once the first
render exists; the pre-convert cache fills in the background.