# phrame

An open-source, self-updating digital photo frame built around a Raspberry Pi
Zero W, a touch-capable panel, a TPhat-style button board, and a graceful
power-switch circuit. Family photos land in shared Google Drive folders or a
NAS share; the frame downloads them in the background, pre-renders them at the
exact panel resolution with date and event captions burned in, and shows them
in event-batched, recency-weighted runs. The device provisions its own Wi-Fi
from its screen (QR + captive portal), is controlled from physical buttons and
a LAN web UI, and updates itself unattended with automatic rollback.

> **Status: running on the frame (2026-12).** The original implementation
> (2018–2020, deployed on a handful of devices) is kept on the untouched
> `master` branch; the fleet is reflashed, so nothing carries over from it.
> The rebuilt product follows the staged plan in
> [`docs/`](docs/): a Zero W runs RPi OS Lite (Trixie) with the engine,
> plugins, pre-convert cache, input/power daemons, a phone web UI and
> first-boot provisioning deployed, and signed releases are tagged on **`main`**,
> the product branch. What is left is mostly owner-side: the tests that need
> a person at the frame are collected in
> [`docs/hardware-checklist.md`](docs/hardware-checklist.md).

## How it is put together

Two tracks, one repository (ADR 0002):

- **Engine** — [ePiframe](https://github.com/MikeGawi/ePiframe) (GPL-3.0),
  pulled in as the `vendor/epiframe` **submodule** of the maintainer's fork
  (<https://github.com/peci1/ePiframe>, branch `phrame`): multi-source
  aggregation, the SQLite library index, ImageMagick preprocessing, the
  fbi/FIM display path, web UI + REST + QR, supervision, and updates with
  rollback. Product changes to the engine live in the fork as commits on
  that branch (ADR 0020).
- **Product layer** — this repository: first-boot Wi-Fi provisioning
  (`provision/`), physical input (`input/`), power and watchdog (`power/`),
  the phone web UI (`webui/`), the SMB/NAS installer (`smb/`), unattended
  deployment (`deploy/`), and the phrame plugins (`plugins/`): burned-in
  captions, event-batched ordering, the pre-convert watcher, and the shared
  plugin library.

```mermaid
graph LR
  GD[Drive shared folders] --> ENG
  SMB[NAS SMB/CIFS] --> ENG[ePiframe engine: index, preprocess, order, display]
  ENG --> CACHE[pre-convert cache] --> FIM[fim on the panel]
  PL[phrame plugins: captions, ordering, preconvert] --> ENG
  PROD[product layer: provision, input, power, web UI, deploy] --> ENG
```

## Repository layout

    phrame/
      docs/            requirements, architecture, ADRs, build/deploy/ops guides
      deploy/          image recipe, ansible system-state manager, release signing
      provision/       first-boot AP + captive portal (picture-frame's pattern,
                       reimplemented for NetworkManager)
      power/           power-switch daemon, watchdog
      input/           input daemon driven by a per-device profile
      webui/           the phone web UI (photos, Wi-Fi, sources)
      smb/             SMB/NAS share installer (units, credentials)
      plugins/         captions, ordering, preconvert watcher, common library
      vendor/epiframe/ the engine: git submodule of the fork's `phrame` branch
      test/            unit, contract, hardware-in-the-loop, manual probes
      box/             3D-printed enclosure (unchanged)

## Development

Requirements: Python 3.11+, [uv](https://docs.astral.sh/uv/).

    python3.11 -m venv .venv
    .venv/bin/pip install uv
    git submodule update --init vendor/epiframe   # the engine (submodule)
    .venv/bin/uv sync --extra dev
    .venv/bin/uv run pytest
    .venv/bin/uv run ruff check .
    .venv/bin/uv run mypy .

CI runs the same commands on GitHub Actions
([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

## Documentation

- [`docs/requirements.md`](docs/requirements.md) — functional and
  non-functional requirements (FR-1…FR-14).
- [`docs/architecture.md`](docs/architecture.md) — target architecture, data
  model and contracts.
- [`docs/adr/`](docs/adr/) — architecture decision records (0001–0022).
- [`docs/build-image.md`](docs/build-image.md) — building a frame microSD.
- [`docs/deploy.md`](docs/deploy.md) — deploying and updating frames.
- [`docs/operations.md`](docs/operations.md) — day-2 operation.
- [`docs/hardware-checklist.md`](docs/hardware-checklist.md) — the tests that
  need a person at the frame: panel, buttons, power switch, provisioning.
- [`docs/device-survey.md`](docs/device-survey.md) — findings from the read-only
  examination of the original bench frame (what runs there today and what to
  preserve into the image recipe).

## Security note

The original repository committed a Google OAuth client secret
(`datasources/client_secret.json`). It is no longer in the tree, but it remains
in the git history — **treat that
credential as compromised and rotate it** in the Google Cloud console. Drive
access moves to a service account (ADR 0011).

## License

GPL-3.0-or-later (ADR 0009) — see [`LICENSE`](LICENSE). The engine submodule
and any ported Apache-2.0 code keep their upstream notices.