# 0006 — Display engine: keep fbi / fbi-improved

- Status: Accepted (2026-12-25)

## Context

The display path must be the lightest thing that works on 512 MB ARMv6. The
legacy code already drove **fbi-improved (FIM)** over a socket, and ePiframe's
HDMI path drives `fbi`. A Chromium/kiosk browser (picture-frame's approach)
is heavy for a Zero W.

## Decision

Keep **fbi / fbi-improved** as the display engine, driven by the engine's
viewer. The legacy `fim_client.py` protocol knowledge stays useful for tests
and is preserved under `test/manual/`.

## Consequences

- Ordering, captioning and preprocessing happen **upstream** of the viewer;
  the viewer only blits ready, panel-resolution renders.
- The legacy control path (XML-RPC + direct `fim_client`) is retired for
  production; the engine's REST API is the single control plane (ADR 0008).
- Replacing the display engine or the enclosure mechanics is out of scope.

## Amendment (2026-12-29): the resident fbi-improved daemon, not a per-photo fbi

The decision stands — the display engine is fbi-improved — but **how** it runs
changed once the frame was measured. Spawning `fbi` per photo cost about two
seconds of every change (process start, framebuffer setup, decode), which is
most of what a viewer needs to do anyway, and it is pure overhead when the
photo is already a ready render on disk.

The frame now runs **fim as a resident daemon** (`phrame-fim.service`) pointed
at one file, and a photo change re-links that file to the next ready render and
sends fim `reload 1;` over its command socket (engine patch `0020`). The
per-photo spawn is gone; `fbi` remains the fallback, selected by
`fim_display = 0`.

Two consequences worth recording:

- **A file name is now a contract.** The daemon watches one path, so "show
  this photo" means "make that path point at that photo" — which is why the
  pre-convert cache hard-links its `final.jpg` into place (ADR 0016) instead of
  copying or rewriting.
- **The console has to stay available.** fim takes the framebuffer, and this
  board only boots reliably with the kernel console on `tty1`; ADR 0022 records
  the interaction and what keeps the panel clean (`-q`, and no login prompt).