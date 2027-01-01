# Architecture decision records

Decisions taken while reviving the phrame project (2026-12). One record per
decision; numbering matches the decision ids (D1–D13) used in
`docs/requirements.md` and `docs/architecture.md`.

Format: short, imperative. Status is one of *Proposed*, *Accepted*,
*Superseded by NNNN*.

| # | Decision | Status |
|---|---|---|
| [0001](0001-photo-sources.md) | Photo sources: Drive shared folders + SMB/CIFS | Accepted |
| [0002](0002-two-tracks-engine-and-product.md) | Two tracks: product repo + vendored engine fork + plugins | Accepted |
| [0003](0003-os-raspberry-pi-os-lite.md) | OS: Raspberry Pi OS Lite 32-bit | Accepted |
| [0004](0004-updates-ansible-pull-plus-engine-ab.md) | Updates: ansible-pull for OS/config, engine updater for app A/B | Accepted |
| [0005](0005-provisioning-port-picture-frame-portal.md) | Provisioning: port picture-frame's AP + captive portal | Accepted |
| [0006](0006-display-engine-fbi.md) | Display engine: keep fbi / fbi-improved | Accepted |
| [0007](0007-language-python-uv.md) | Language: Python 3.11, uv-managed | Accepted |
| [0008](0008-no-ros2.md) | No ROS 2; IPC = REST + SQLite + systemd | Accepted |
| [0009](0009-license-gpl3.md) | License: GPL-3.0-or-later | Accepted |
| [0010](0010-app-level-ab-only-phase1.md) | App-level A/B only in phase 1 | Accepted |
| [0011](0011-drive-auth-service-account-first.md) | Drive auth: service account first, verified app later | Accepted |
| [0012](0012-retire-old-updater.md) | Retire the old root-run updater after migration | Accepted |
| [0013](0013-event-batched-ordering.md) | Default ordering: event-batched runs | Accepted |
| [0014](0014-ordering-hook-design.md) | Wiring the ordering policy into the engine (hook design) | Accepted |
| [0015](0015-smb-source.md) | SMB/NAS source: generated mount units, not an engine plugin | Accepted |
| [0016](0016-preconvert-cache-final-display-file.md) | Pre-convert cache: the final display file, JPEG, linked into place | Accepted |
| [0017](0017-conversion-status-records.md) | Conversion status records: the display picks only converted photos | Accepted |
| [0018](0018-sd-write-budget.md) | SD-card write budget: what may write, what must not | Accepted |
| [0019](0019-preconvert-watcher-service.md) | Pre-convert watcher runs as its own nice'd service | Accepted |
| [0020](0020-epiframe-vendoring-strategy.md) | How the build obtains the ePiframe source (vendored copy vs submodule vs clone) | Accepted |
| [0021](0021-statusbar-font-console-codec.md) | Statusbar text: a Latin-2 console font and the original's charmap | Accepted |
| [0022](0022-caption-layout-and-panel-console.md) | Caption layout (translucent stripe) and the panel console | Accepted |
| [0023](0023-ansible-single-system-state-manager.md) | Ansible is the single system-state manager; the updater is its only invoker | Accepted |