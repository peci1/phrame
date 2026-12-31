# 0019 — The pre-convert watcher as its own service

## Context

The `phrame_preconvert` watcher runs as a background thread of the ePiframe
service (ADR 0016/0017). It converts with ImageMagick on a single-core Zero W,
and the conversion is bulk work: during a cache fill the machine runs hot and
a photo change (which must stay fast — the user flips through photos with the
buttons) competes with the watcher for the one CPU. The thread design yields
to photo changes (`Frame.busy`), but the yield only happens between photos
inside one conversion pass boundary, and a hung or runaway conversion still
lives and dies with the service process.

The bench measurements that motivated the split: a photo change takes ~2 s
(~1.2 s of it the engine's selection) while a conversion takes ~3–4 s; with
both in one process on one core, the change waits for whatever the watcher is
doing at that moment.

## Decision

The watcher can run as **its own systemd service** instead of the engine's
thread:

- The plugin gains an `in_service` setting (default `1`). With `0`, the
  engine's service thread returns at once (logging why) and the deployment
  runs `python -m phrame_preconvert` under `phrame-preconvert.service`.
- The unit runs **nice** (`Nice=10`, `IOSchedulingClass=best-effort`,
  `IOSchedulingPriority=7`): the kernel preempts conversions in favour of the
  photo change, which is the responsiveness guarantee the thread could only
  give by yielding between photos.
- It has its **own restart policy** (`Restart=on-failure`, `RestartSec=10`):
  a watcher crash no longer takes the slideshow down, and a hung conversion is
  killed and the watcher restarted without touching the service.
- The watcher loop moved out of `service_thread` into `Plugin.run(host, stop)`
  so both hosts share it. `service_thread` keeps the in-service behaviour and
  the new module `__main__.py` is the standalone entry point.
- The standalone host cannot see the service's in-process busy state, so its
  `busy` is derived from the **PID file** the service holds while a photo
  change (`epiframe prepare`) runs (`holder_runs`) — the same signal the
  service itself uses for its lock. The watcher still yields while a change
  is in flight.
- The two hosts are mutually exclusive by construction: with `in_service = 1`
  the thread runs and the unit is not installed; with `0` the thread returns
  immediately and the unit owns the watcher. They never convert the same
  photo twice (the cache and the conversion records make a double pass
  harmless anyway).

The product unit (`plugins/phrame_preconvert/phrame-preconvert.service`) uses
the image recipe's paths (`/opt/phrame/venv`, `PYTHONPATH=/opt/phrame/plugins`,
`User=phrame`); the bench runs a variant adapted to the source-tree install
(`User=pi`, the bench venv), kept on the device.

## Consequences

- Photo changes get the CPU first during cache fills; the fill itself runs
  slower (nice), which is fine — it is bulk work that finishes in the
  background.
- A broken photo conversion can no longer destabilise the slideshow: the two
  processes are separate, and the watcher's per-pass exception handling and
  the unit's restart policy contain failures.
- The `busy` signal for the standalone watcher is the PID file, so a photo
  change that runs entirely inside the service process (the display refresh
  after `prepare`) is not seen — the watcher converts between photos anyway,
  which is exactly when it should.
- The engine's own selection cost (~1.2 s on the Zero W, `ORDER BY RANDOM()`
  probes) is untouched by this change; it is the next latency target if the
  button response still feels slow once conversions are out of the way.