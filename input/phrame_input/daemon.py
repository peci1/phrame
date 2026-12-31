"""The input daemon loop (``input/phrame_input/daemon.py``).

Hardware-free and unit-tested: it consumes :class:`~input.phrame_input.routing.Event`
values from an injected backend, routes them through the
:class:`~input.phrame_input.routing.EventRouter` and runs the resulting
:class:`~input.phrame_input.actions.Action` on an injected executor. The real
backends (TPhat / touch) and the engine REST executor are wired in
``__main__`` and verified on the Raspberry Pi.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Iterator, Sequence
from typing import Protocol

from .actions import Action, ActionExecutor
from .profile import DeviceProfile
from .routing import Event, EventRouter

logger = logging.getLogger(__name__)


class InputBackend(Protocol):
    """A source of input events (TPhat buttons or a touch screen)."""

    def events(self) -> Iterator[Event]:
        """Yield events until the hardware goes away."""
        ...

    def close(self) -> None:
        """Release the hardware."""
        ...


def run(profile: DeviceProfile, *, backend: InputBackend, executor: ActionExecutor) -> None:
    """Consume backend events, running each routed action; returns when the
    backend is exhausted.

    A failing action (the engine busy, a transient REST error) is logged and
    skipped -- one bad call must not take the input daemon down, which is the
    resilience the legacy ``except: pass`` loops had but without swallowing
    everything.
    """
    router = EventRouter(profile)
    try:
        for event in backend.events():
            _run_event(event, profile, router, executor)
    finally:
        backend.close()


def _run_event(
    event: Event, profile: DeviceProfile, router: EventRouter, executor: ActionExecutor
) -> None:
    """Route one event and run its action; a failing action is logged and
    skipped (the engine busy, a transient REST error) -- one bad call must not
    take the input daemon down, which is the resilience the legacy
    ``except: pass`` loops had but without swallowing everything."""
    action = router.route(event)
    if action is None:
        return
    source = event.button if event.button is not None else f"touch@{event.x:.0f}"
    # While the provisioning access point is up the slideshow is down and the
    # engine is unreachable; only the Wi-Fi key is acted on, and it answers a
    # press of *any* length: the short press of the key whose long press raises
    # the AP toggles it back down too (the owner expected both, 2026-12-31).
    # Every other press is dropped here instead of being queued: a queued press
    # is what replayed in a burst when a blocked session finally returned (the
    # 2026-12-31 finding).
    if getattr(executor, "ap_active", False):
        if action is not Action.WIFI_AP and not _wifi_key_press(profile, event):
            logger.info("input: %s -> %s dropped (access point up)", source, action.value)
            return
        if action is not Action.WIFI_AP:
            action = Action.WIFI_AP
    logger.info("input: %s -> %s", source, action.value)
    try:
        executor.execute(action)
    except Exception:
        logger.exception("input action %s failed", action)


def _wifi_key_press(profile: DeviceProfile, event: Event) -> bool:
    """Whether ``event`` is a press of the Wi-Fi key, of any hold length.

    The Wi-Fi key is the one whose *long* binding is :attr:`Action.WIFI_AP`
    (D on the frames). While the access point is up its short press must
    toggle the AP back down as well -- the hold distinction exists to keep the
    key's normal action (the QR) out of the way, and there is nothing else to
    do while a provisioning session runs.
    """
    return event.button is not None and profile.long_bindings.get(event.button) is Action.WIFI_AP


def run_all(
    profile: DeviceProfile, *, backends: Sequence[InputBackend], executor: ActionExecutor
) -> None:
    """Consume the events of every backend until all of them are exhausted.

    The frames carry more than one input hardware (the TPhat button board and
    a touch screen): a pump thread feeds each backend's events into one queue
    and the loop routes them together -- the debounce is per event time, so
    two backends never fight over it. Returns when every backend is done.
    """
    pending = len(backends)
    events: queue.Queue[Event | None] = queue.Queue()

    def pump(backend: InputBackend) -> None:
        try:
            for event in backend.events():
                events.put(event)
        except Exception:
            logger.exception("an input backend stopped")
        finally:
            events.put(None)  # this backend is done

    threads = [threading.Thread(target=pump, args=(b,), daemon=True) for b in backends]
    for thread in threads:
        thread.start()
    router = EventRouter(profile)
    done = 0
    try:
        while done < pending:
            event = events.get()
            if event is None:
                done += 1
                continue
            _run_event(event, profile, router, executor)
    finally:
        for backend in backends:
            backend.close()
