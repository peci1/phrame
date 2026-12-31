# 0002 — Two tracks: product repo + vendored engine fork + plugins

- Status: Accepted (2026-12-25)

## Context

The project needs a finished photo pipeline (multi-source sync, SQLite index,
preprocessing, ordering, display, web UI, supervised updates) — roughly 60% of
the work — plus device-specific product layers (power circuit, TPhat/touch
input, enclosure, provisioning, fleet deployment) that no upstream project
has. The user asked to develop both tracks simultaneously.

Candidate engines: **ePiframe** (GPL-3.0, Python — multi-source merge, SQLite
index scaling past 100k photos on a Zero W, ImageMagick preprocessing, fbi
display path, web UI + REST + QR, watchdog, updates with rollback, plugin API)
and **picture-frame** (Apache-2.0, Go — Zero W-verified kiosk, AP/captive
portal, heartbeat-guarded self-update, but no Drive/SMB sources).

## Decision

- **Track A (engine):** pin [ePiframe](https://github.com/MikeGawi/ePiframe)
  to an upstream tag, vendor it read-only under `vendor/epiframe/`, and keep a
  GitHub fork for contribution/PR flow. Product changes to the engine go
  through a small rebasable patch series (`patches/epiframe/`, ≤10 patches).
- **Track B (product):** this repo. It owns provisioning, input, power,
  deployment, and phrame policy as **plugins** installed into the engine at
  build time (`plugins/phrame_captions`, `plugins/phrame_ordering`,
  `plugins/phrame_smb`).
- picture-frame is not adopted as a product; its provisioning portal *pattern*
  (self-hosted AP + captive portal + panel QR + AP fallback) is reimplemented
  in `provision/` (ADR 0005), so no Apache-2.0 code is taken.

## Consequences

- Rejected alternatives: replacing this repo's tree with an ePiframe fork
  (loses product identity and history), a three-tree monorepo (three build
  paths in CI), adopting picture-frame wholesale (Go rewrite of the photo
  pipeline, browser-based kiosk on 512 MB ARMv6).
- Upstream drift is contained by vendoring + a small patch series + monthly
  rebases; a full vendored copy means the fleet runs even if upstream stalls.
- GPL-3.0 compatibility is required for anything distributed with the engine
  (see ADR 0009).

## Amendment (2026-12-31) — Track A's mechanism changed

The vendoring mechanism chosen here (a read-only copy plus a patch series)
was replaced by ADR 0020's amendment: `vendor/epiframe` is now a **git
submodule** of the maintainer's fork (<https://github.com/peci1/ePiframe>,
branch `phrame`), and the fork carries the product's changes as commits —
there is no patch series in this repository any more. The two-track split
itself — the engine track and the product track — is unchanged.