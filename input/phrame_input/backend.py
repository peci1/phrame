"""Input backends (``input/phrame_input/backend.py``).

Hardware-facing adapters that normalise native events into
:class:`~input.phrame_input.routing.Event` values:

* :class:`TPhatBackend` -- the TPhat button board via the ``touchphat``
  library (button release -> event), as ``legacy/touchphat-control.py`` used.
* :class:`TouchBackend` -- a touch screen via ``evdev`` (tap -> event at the
  tap's x), as ``legacy/touchscreen-control.py`` used.

Both import their hardware library lazily, so this module imports cleanly on
the development host; the loops themselves are **verified on the Raspberry Pi**
(they need the physical board / ``/dev/input``). The routing around them is
unit-tested on the host.
"""

from __future__ import annotations

import logging
import os
import queue
import time
from collections.abc import Iterator
from typing import Any

from .routing import Event

logger = logging.getLogger(__name__)

# TPhat buttons, in the legacy touchphat-control.py order
TPHAT_BUTTONS = ("Back", "Enter", "A", "B", "C", "D")

# How often the tap loop wakes on its own to check the device is still there.
_LIVENESS_INTERVAL = 5.0
# A device that stays away logs at most one warning per this many seconds.
_WARN_INTERVAL = 60.0


class TPhatBackend:
    """TPhat button board; yields an event on each button release.

    The hold time is recorded (press -> release) so the router can tell a short
    press from a long one -- the Wifi key is C held down. If the touchphat
    library exposes no press events, this degrades to release-only: holds are
    reported as ``0.0`` and long-press bindings simply never fire, rather than
    the daemon failing to start.
    """

    def __init__(self, buttons: tuple[str, ...] = TPHAT_BUTTONS) -> None:
        self._buttons = buttons
        self._queue: queue.Queue[Event] = queue.Queue()
        self._started = False
        self._press_t: dict[str, float] = {}

    def events(self) -> Iterator[Event]:
        import touchphat  # Pi-only: the TPhat library

        if not self._started:
            for name in self._buttons:
                self._register_press(touchphat, name)
                touchphat.on_release(name)(self._make_release_handler(name))
            self._started = True
        while True:
            yield self._queue.get()

    def _register_press(self, touchphat: Any, name: str) -> None:
        # The press handler only stamps the press time; the release handler
        # computes the hold. The vendored library exposes the press callback as
        # ``on_touch`` (the pads are capacitive -- a "touch" *is* the press);
        # some versions name it ``on_press``. A library with neither leaves
        # holds at 0.0 and long-press bindings never fire -- the Wifi key (C
        # held down) stayed dead on the frame until this looked for
        # ``on_touch`` too (2026-12-30: short presses worked, the long press
        # did nothing, because every release reported held_s = 0.0).
        on_press = getattr(touchphat, "on_press", None) or getattr(touchphat, "on_touch", None)
        if on_press is not None:
            on_press(name)(self._make_press_handler(name))

    def _make_press_handler(self, name: str):
        def handler(_event: object) -> None:
            self._press_t[name] = time.monotonic()

        return handler

    def _make_release_handler(self, name: str):
        def handler(_event: object) -> None:
            now = time.monotonic()
            held_s = now - self._press_t.pop(name, now)
            self._queue.put(Event(button=name, t=now, held_s=held_s))

        return handler

    def close(self) -> None:
        # the touchphat library has no explicit teardown; the queue is GC'd
        pass


def find_touch_device(pattern: str = "/dev/input/event*") -> str | None:
    """The first input device that looks like a touch screen (absolute axes),
    or None when no screen is present (the bench's screen is USB and its
    device node can move between boots)."""
    import glob

    from evdev import InputDevice, ecodes  # Pi-only: /dev/input access

    for path in sorted(glob.glob(pattern)):
        # InputDevice is not a context manager (evdev has no __enter__/__exit__);
        # open it and close it explicitly.
        device = None
        try:
            device = InputDevice(path)
            if ecodes.EV_ABS in device.capabilities():
                return path
        except OSError:
            continue
        finally:
            if device is not None:
                device.close()
    return None


class TouchBackend:
    """Touch screen via evdev; yields an event at each tap's x coordinate.

    The device comes from the profile (``touch_device``) or is detected as the
    first input device with absolute axes; a screen plugged in later (or
    re-enumerating after a glitch) is found again -- the legacy daemon retried
    the same way.

    The device lifecycle is logged (open / gone / rediscovered): the screen of
    2026-12-30 dropped off the USB bus and re-enumerated as a new device twice
    in one day, and the daemon's silence about it turned a thirty-second
    ``journalctl`` grep into a multi-hour forensic session.
    """

    def __init__(self, device: str | None = None, retry_seconds: float = 10.0) -> None:
        self._device = device
        self._retry = retry_seconds
        self._last_warning: float | None = None

    def events(self) -> Iterator[Event]:
        from evdev import InputDevice  # Pi-only: /dev/input access

        while True:
            path = self._device or find_touch_device()
            if path is None:
                self._warn("touch: no touch screen on the bus; retrying every %.0f s", self._retry)
                time.sleep(self._retry)
                continue
            device = None
            try:
                device = InputDevice(path)
                logger.info("touch: reading %s (%s)", path, device.name)
                yield from _taps(device)
            except OSError as exc:
                self._warn(
                    "touch: %s went away (%s); rediscovering every %.0f s",
                    path,
                    exc,
                    self._retry,
                )
                time.sleep(self._retry)  # went away or is not readable yet
            finally:
                if device is not None:
                    device.close()

    def _warn(self, message: str, *args: object) -> None:
        """Rate-limited warning: a screen that stays away would log every retry."""
        now = time.monotonic()
        if self._last_warning is None or now - self._last_warning >= _WARN_INTERVAL:
            logger.warning(message, *args)
            self._last_warning = now

    def close(self) -> None:
        pass


def _taps(device: Any) -> Iterator[Event]:
    """The tap events of an open evdev device (touch down == a tap).

    The loop wakes on its own every :data:`_LIVENESS_INTERVAL` seconds to check
    the device is still there: a screen that vanishes from the USB bus and
    re-enumerates as a *new* device leaves this file descriptor behind with no
    wakeup -- ``select`` on it blocks forever, the ``OSError`` the backend
    reconnects on never happens, and the daemon sits deaf on the dead handle
    until someone restarts it (exactly what happened on 2026-12-30, after the
    screen re-enumerated twice). The periodic check compares the descriptor's
    identity -- device number *and* inode -- with the node's; when they differ
    or the node is gone, an :class:`OSError` is raised and the backend
    re-detects the new instance.

    The inode matters: the kernel reuses the same (major, minor) for a
    re-created input device -- the screen of 2026-12-30 came back as 13:64
    again after every USB reset -- so a device-number-only check passes on the
    dead handle and the daemon stays deaf forever.
    """
    import select

    from evdev import ecodes

    last_x = 0
    while True:
        ready, _, _ = select.select([device.fd], [], [], _LIVENESS_INTERVAL)
        if not ready:
            _raise_if_re_enumerated(device)
            continue
        for raw in device.read():
            if raw.type == ecodes.EV_ABS and raw.code in (
                ecodes.ABS_X,
                ecodes.ABS_MT_POSITION_X,
            ):
                last_x = raw.value
            elif raw.type == ecodes.EV_KEY and raw.code == ecodes.BTN_TOUCH and raw.value == 1:
                yield Event(button=None, x=float(last_x), t=time.monotonic())


def _raise_if_re_enumerated(device: Any) -> None:
    """Raise :class:`OSError` when the descriptor no longer belongs to the
    device at its path (the screen re-enumerated, or the node is gone).

    The identity compared is ``(st_dev, st_ino)`` -- not the device number:
    the kernel reuses the same (major, minor) for a re-created input device,
    so a device-number-only check passes on the dead handle (the 2026-12-30
    screen came back as 13:64 after every USB reset)."""
    try:
        fd_id = _file_identity(device.fd)
        node_id = _file_identity_at(device.path)
    except OSError as exc:
        raise OSError(f"touch screen {device.path} went away") from exc
    if fd_id != node_id:
        raise OSError(f"touch screen re-enumerated: fd is {fd_id}, node is {node_id}")


def _file_identity(fd: int) -> tuple[int, int]:
    """The (device, inode) pair behind an open descriptor."""
    stat_result = os.fstat(fd)
    return (stat_result.st_dev, stat_result.st_ino)


def _file_identity_at(path: str) -> tuple[int, int]:
    """The (device, inode) pair of a device node."""
    stat_result = os.stat(path)
    return (stat_result.st_dev, stat_result.st_ino)
