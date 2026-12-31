"""Provisioning operations (``provision/phrame_provision/operations.py``).

The provisioning state machine (``state.py``) is pure logic over an
:class:`Operations` seam: every hardware or network action it needs -- raise
the access point, talk to NetworkManager, draw a QR on the panel, serve the
captive portal -- is a method of this protocol. On the frame the methods are
implemented with ``nmcli``/``hostapd``/the panel; in tests they are a recorder.
Keeping them behind the protocol is what makes the state machine testable on
the host, exactly as for the power and input daemons.

The concrete implementations (AP, captive portal HTTP, QR, ``nmcli``) are
verified on the Raspberry Pi; see ADR 0005.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class Operations(Protocol):
    """The hardware/network actions provisioning needs."""

    def network_configured(self) -> bool:
        """True when a Wi-Fi network is configured (a saved profile) or connected.

        This -- not "is a network currently reachable" -- gates the automatic
        access point: only a frame with no Wi-Fi configured *at all* raises one
        by itself. A configured-but-unreachable network does not (the owner
        re-provisions manually with the Wifi key).
        """
        ...

    def portal_url(self) -> str:
        """The captive-portal URL shown as a QR while provisioning."""
        ...

    def raise_ap(self) -> None:
        """Bring up the access point the owner joins to configure Wi-Fi."""
        ...

    def teardown_ap(self) -> None:
        """Take the access point down once a network is connected."""
        ...

    def show_qr(self, text: str) -> None:
        """Render ``text`` as a QR code on the panel."""
        ...

    def clear_panel(self) -> None:
        """Clear whatever the panel was showing."""
        ...

    def show_error(self, message: str) -> None:
        """Tell the owner the last connection attempt failed."""
        ...

    def wait_for_credentials(self) -> tuple[str, str] | None:
        """Block until the portal yields ``(ssid, password)``.

        ``None`` means the owner gave up (or a hard timeout): stop
        provisioning rather than loop forever.
        """
        ...

    def connect_wifi(self, ssid: str, password: str) -> bool:
        """Try to connect to ``ssid``; True on success."""
        ...

    def start_engine(self) -> None:
        """Hand over to the slideshow engine (provisioning is complete)."""
        ...

    def lan_ip(self) -> str | None:
        """The frame's LAN address, for the web-UI QR after provisioning."""
        ...
