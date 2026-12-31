"""The fim display backend (engine patch 0020).

A photo change must not start a viewer: fim runs as its own service and the
display sends it a ``reload`` over its command socket, so the resident fim
re-reads the shown file the install just re-linked.
"""

import socket
import threading
import time

import pytest
from epiframe.display import fim as fim_module
from epiframe.display.base import DisplayError
from epiframe.display.fim import RELOAD, FimDisplay


def _serve(received):
    """A one-shot TCP listener; returns (socket, port). The first connection's
    payload is appended to ``received``."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def accept():
        conn, _ = srv.accept()
        received.append(conn.recv(4096))
        conn.close()

    threading.Thread(target=accept, daemon=True).start()
    return srv, port


def test_show_sends_reload():
    received = []
    srv, port = _serve(received)
    FimDisplay(port=port).show("photo.jpg")
    deadline = time.monotonic() + 5
    while not received and time.monotonic() < deadline:
        time.sleep(0.01)
    srv.close()
    assert received and received[0] == RELOAD.encode()


def test_show_unreachable_raises(monkeypatch):
    monkeypatch.setattr(fim_module, "RETRY_SECONDS", 0.2)
    monkeypatch.setattr(fim_module, "RETRY_POLL", 0.05)
    with pytest.raises(DisplayError):
        FimDisplay(port=1).show("photo.jpg")  # nothing listens on port 1
