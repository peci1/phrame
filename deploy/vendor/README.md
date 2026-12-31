# Vendored hardware libraries — TPhat / Cap1xxx

The input daemon's TPhat backend (`input/phrame_input/backend.py`) imports the
`touchphat` library, which drives the **Cap1166** capacitive-touch button board
on the TPhat HAT over I²C. These two libraries are vendored here because:

- they are **not** in any Raspberry Pi OS / Debian repository (no `apt` package
  on Trixie), and
- the versions below are the **exact ones proven to work on the frame hardware**
  (they shipped in the original phrame image, Raspbian Stretch era).

`deploy/device/setup.sh` installs them onto the daemon's import path
(`/opt/phrame/src`, which the unit's `PYTHONPATH` drop-in already carries), so
`import touchphat` / `import cap1xxx` resolve for the system python the daemon
runs on.

## Contents and provenance

| File | Upstream | Version | License |
|---|---|---|---|
| `cap1xxx.py` | <https://github.com/pimoroni/cap1xxx> | 0.1.3 | MIT (Pimoroni Ltd) |
| `touchphat/__init__.py` | <https://github.com/pimoroni/touch-phat> | 0.0.1 | MIT (Pimoroni Ltd) |

The full MIT copyright notices are kept in `cap1xxx-copyright` and
`touchphat-copyright` (Debian `copyright` files from the original image).

Runtime dependencies (installed via apt, **not** vendored): `python3-smbus`
(`import smbus`) and `python3-rpi-lgpio` (provides `import RPi.GPIO`). I²C must
be enabled in the boot `config.txt` (`dtparam=i2c_arm=on`) — see
`deploy/image/README.md`.

## Local change vs upstream

`cap1xxx.py` carries **one** change, marked with a `# phrame:` comment:

- `StoppableThread.start()`/`stop()` called `Thread.isAlive()`, which was
  **removed in Python 3.9**. The frame runs Python 3.13, so the touch-polling
  thread (`AsyncWorker`, started on the first `on()`/`on_touch()` registration)
  would raise `AttributeError` and the board would never report touches. The two
  calls are `is_alive()` — the documented replacement, identical behaviour.

`touchphat/__init__.py` is **unmodified** upstream code.

If upstream ever publishes a Python 3.9+-compatible release, prefer it over this
vendored copy; until then this is the minimal, hardware-proven pair.