"""Provisioning state machine (``provision/phrame_provision/state.py``).

First-boot Wi-Fi provisioning as an explicit, testable state machine (ADR
0005). The automatic access point is raised *only* for a frame with no Wi-Fi
configured at all (a factory-fresh device); a frame that already has a network
configured -- even one that is currently unreachable -- hands over to the
engine instead. When an AP is raised, the frame shows a QR of the captive
portal and waits for the owner to submit credentials. On success it tears the
AP down and starts the engine; on failure it shows the error and returns to the
portal for another attempt (the AP stays up across retries), up to
``max_attempts``. Re-provisioning a configured frame is a manual action (the
Wifi key), not something this machine does on its own.

Every hardware action goes through the injected :class:`Operations`, so the
transitions are unit-tested on the host and the real ``nmcli``/AP/portal/QR
implementations are verified on the Pi.
"""

from __future__ import annotations

from enum import Enum, auto

from .operations import Operations


class State(Enum):
    """The provisioning states."""

    CHECK_NETWORK = auto()
    RAISE_AP = auto()
    SERVE_PORTAL = auto()
    CONNECTING = auto()
    START_ENGINE = auto()
    DONE = auto()
    FAILED = auto()


TERMINAL = (State.DONE, State.FAILED)


class Provisioner:
    """Drives :class:`State` transitions over an :class:`Operations`."""

    def __init__(self, ops: Operations, *, max_attempts: int | None = None) -> None:
        self.ops = ops
        self.max_attempts = max_attempts
        self.state = State.CHECK_NETWORK
        self.attempts = 0
        self._ssid = ""
        self._password = ""

    @property
    def finished(self) -> bool:
        return self.state in TERMINAL

    def step(self) -> State:
        """Advance the machine by exactly one step; return the new state."""
        if self.state is State.CHECK_NETWORK:
            return self._check_network()
        if self.state is State.RAISE_AP:
            return self._raise_ap()
        if self.state is State.SERVE_PORTAL:
            return self._serve_portal()
        if self.state is State.CONNECTING:
            return self._connecting()
        if self.state is State.START_ENGINE:
            return self._start_engine()
        return self.state  # DONE / FAILED are terminal

    def run(self) -> State:
        """Step until a terminal state; returns ``DONE`` or ``FAILED``."""
        while not self.finished:
            self.step()
        return self.state

    # ------------------------------------------------------------------ states

    def _check_network(self) -> State:
        # The automatic AP is for a frame with no network configured at all;
        # a configured (even if unreachable) network hands over to the engine.
        self.state = State.START_ENGINE if self.ops.network_configured() else State.RAISE_AP
        return self.state

    def _raise_ap(self) -> State:
        self.ops.raise_ap()
        self.ops.show_qr(self.ops.portal_url())
        self.state = State.SERVE_PORTAL
        return self.state

    def _serve_portal(self) -> State:
        credentials = self.ops.wait_for_credentials()
        if credentials is None:
            self.state = State.FAILED  # the owner gave up
        else:
            self._ssid, self._password = credentials
            self.state = State.CONNECTING
        return self.state

    def _connecting(self) -> State:
        if self.ops.connect_wifi(self._ssid, self._password):
            self.ops.teardown_ap()
            self.state = State.START_ENGINE
        else:
            self.attempts += 1
            if self.max_attempts is not None and self.attempts >= self.max_attempts:
                self.state = State.FAILED
            else:
                self.ops.show_error(f"Could not connect to {self._ssid!r}; try again.")
                self.state = State.SERVE_PORTAL  # the AP stays up for a retry
        return self.state

    def _start_engine(self) -> State:
        self.ops.start_engine()
        ip = self.ops.lan_ip()
        if ip:
            self.ops.show_qr(f"http://{ip}/")  # the web-UI QR
        else:
            self.ops.clear_panel()
        self.state = State.DONE
        return self.state
