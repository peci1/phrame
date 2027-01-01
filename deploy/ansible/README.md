# deploy/ansible — the system-state manager (ADR 0023)

One declarative definition of "a configured frame". The same playbook tree
builds an image on the build host and converges a running frame, so an image
and a converged frame cannot drift.

## Layout

```
site.yml                     the single entry point; roles split by tag group
inventory/localhost.ini      the frame configures itself
group_vars/phrame_frames.yml fleet-wide knobs + the dual-mode contract
tasks/image_chroot.yml       bind-mounts + resolv.conf for an offline chroot
tasks/image_chroot_teardown.yml
roles/
  base/       packages, locale, timezone, and (image builds only) the
              bootstrap + provisioning install
  network/    NetworkManager, Wi-Fi powersave fix
  users/      the service user + state dirs + hardware groups
  watchdog/   RuntimeWatchdogSec
  tweaks/     hostname, kernel console loglevel, SD budget
  boot/       boot-partition edits that need no fleet data: panel-console
              healing (cmdline.txt) + the I2C bus line (config.txt)
  trim/       the boot trim (mask/disable units)
  updates/    unattended-upgrades, logrotate
  phrame/     the per-device input profile; removes the retired ansible-pull
              units from any frame that ever had them
  release/    the application into its A/B slot (the migrated setup.sh)
  fleet/      hostname + sources via deploy/apply_fleet_config.py
```

## Tag groups

| Tag | Runs | Invoked by |
|---|---|---|
| `os` | base, network, users, watchdog, tweaks, boot, trim, updates, phrame | image build; updater once per release (marker-guarded, best-effort); `prepare.sh --live` |
| `tail` | `tweaks` (hostname/sysctl/SD-budget) + `boot` (panel-console heal, I2C) + `trim` | `prepare_rootfs.sh --tail/--live` |
| `release` | release | updater/bootstrap install; rollback convergence; `setup.sh` |
| `fleet` | fleet | updater/bootstrap every cycle (best-effort) |

The updater runs the playbook with ansible's staging directories on tmpfs
(`ansible_remote_tmp` in the inventory, `ANSIBLE_LOCAL_TEMP` in the units) --
per-task module staging never lands on the SD card.

## Dual mode: image build vs live frame

- **`phrame_root`** (default `/`) prefixes every path — it works against a
  mounted image and a live frame with no task duplication.
- **`phrame_image_build`** (default `false`) guards only the tasks that
  genuinely cannot run offline (apt via `chroot`, systemd enable via
  wants-symlinks, `hostnamectl`, service start), each with the file-level
  equivalent the shell recipe used. `tasks/image_chroot.yml` does the
  bind-mount dance; the wrapper keeps its own umount trap as a belt.
- The `updates` role reads the distro identity from the *target's*
  `/etc/os-release` — correct in a chroot (where gathered facts would describe
  the build host) and on a live frame alike.
- The `group`/`user`/`file` modules resolve names against the *running*
  system's user database, so on a build host they would touch the build
  host's users, not the image's. The `users` role therefore uses chroot
  commands (`getent`/`groupadd`/`useradd`/`usermod`/`install -d`) for the
  image path and the idempotent modules for live frames; the same applies to
  any `owner:`/`group:` on a copied file.

## Rules

- **Idempotent**: a frame that is already correct changes nothing. The gate
  every phase ends with: *run twice, second run `changed=0`*.
- **No secrets anywhere in this tree.** Fleet ymls stay secret-free; age
  decryption stays in `prepare_boot.py` on the build host; the `fleet` role
  reads only non-secret references.
- **Playbooks run only from verified checkouts** — the updater verifies the
  tag with minisign before invoking `ansible-playbook`.
- **No per-run state on the card**: no ansible log files, no callback
  whitelists writing to disk (ADR 0018's write budget).
- **Only `ansible.builtin`** — no collections beyond the core.

## Running it by hand

```sh
# image (via the wrapper, which elevates and sets the image vars):
deploy/image/prepare_rootfs.sh /mnt/phrame-root phrame-abcdef

# a running frame:
sudo ansible-playbook -i deploy/ansible/inventory/localhost.ini \
    deploy/ansible/site.yml --tags os

# one release by hand (the wrapper keeps the setup.sh CLI):
deploy/device/setup.sh --engine-tarball deploy/device/dist/epiframe-src.tar.gz
```