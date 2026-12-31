# 0007 — Language: Python 3.11, uv-managed

- Status: Accepted (2026-12-25)

## Context

The engine (ePiframe) is Python. The legacy phrame code is Python. The device
runs Raspberry Pi OS Lite 32-bit (Trixie, ADR 0003 amended), which ships
Python 3.13, and piwheels provides armv6 wheels for it (verified 2026-12-26:
e.g. Pillow `cp313-linux_armv6l`). A Go rewrite would only be justified by
adopting picture-frame wholesale, which was not chosen (ADR 0002).

## Decision

- **Python 3.11** for the engine, plugins and product daemons; `requires-python
  = ">=3.11"`.
- **uv** for dependency management and a locked, reproducible environment
  (`pyproject.toml` + `uv.lock`); a virtualenv lives inside the repo, nothing
  is installed on the host OS.
- Tooling: **ruff** (lint + format), **mypy** (types), **pytest** (tests), all
  run from CI (`.github/workflows/ci.yml`).

## Consequences

- Rejected: rewriting in Go (only justified by adopting picture-frame), system
  `pip install` on the host (breaks reproducibility and the no-host-install
  constraint).
- The vendored engine keeps its own dependency set; plugins declare theirs.