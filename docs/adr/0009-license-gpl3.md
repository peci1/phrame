# 0009 — License: GPL-3.0-or-later

- Status: Accepted (2026-12-25)

## Context

The engine (ePiframe) is GPL-3.0. Anything distributed together with it must
be GPL-3.0-compatible. The project is explicitly open source so anyone can run
their own frames; there is no commercial store channel.

## Decision

License the whole repository **GPL-3.0-or-later** (see `LICENSE`). Decide and
state it before the first public release.

## Consequences

- Rejected: a permissive product layer (incompatible once combined with the
  GPL engine) and proprietary licensing (contradicts the open-source goal).
- Ported picture-frame code (Apache-2.0) is compatible and keeps its notice
  (ADR 0005).
- The vendored engine keeps its upstream GPL-3.0 notice under
  `vendor/epiframe/`.