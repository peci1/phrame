"""phrame input daemon: profile-driven physical controls (FR-11).

One daemon replaces the two hardcoded legacy scripts
(``touchphat-control.py``, ``touchscreen-control.py``):

* :mod:`phrame_input.profile` -- the device profile (backend, bindings, touch
  zones, debounce), loaded from ``profile.yaml`` (see ``profile.example.yaml``).
* :mod:`phrame_input.routing` -- the tested core: events to actions, with
  debounce.
* :mod:`phrame_input.daemon` -- the loop, hardware-free (backend + executor
  injected).
* :mod:`phrame_input.backend` -- the TPhat / touch adapters (verified on the
  Pi).
* :mod:`phrame_input.rest` -- the engine REST executor: actions to
  ``/api/action=`` and ``/api/settings`` calls (standard library only; a ``409``
  "frame busy" is logged and skipped, not raised).
* :mod:`phrame_input.__main__` -- the wiring: profile + backend + executor.

The engine's commands cover ``next`` and ``previous`` (the latter via the
ordering hook, ADR 0014) and ``hold toggle`` (play/pause); the delay button
cycles the ``slide_interval`` setting. The QR button has no engine command that
draws on the panel yet, so it is a logged no-op for now.
"""
