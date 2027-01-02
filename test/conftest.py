"""Shared test setup for the phrame product layer.

The engine's ``PluginManager`` binds the plugin directory as the package
``plugins`` on the device; on the host ``plugins/`` is a real package (it
carries the ``__init__.py`` marker) and the repository root goes on
``sys.path`` — tests and mypy then see exactly the module layout the frame
runs, and relative imports like ``from ..phrame_common import ...`` resolve
the same way in both worlds.

The engine ships its own plugin testing kit (``epiframe.plugins.testing``);
its fixtures are re-exported here so every test module can use them.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from epiframe.config.manager import ConfigManager
from epiframe.plugins.base import Plugin, PluginContext
from epiframe.plugins.testing import (  # noqa: F401  (pytest fixtures)
    global_config,
    make_photo,
    make_tile,
    plugin_problems_file,
)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PLUGINS_DIR = ROOT / "plugins"


@pytest.fixture(scope="session")
def system_command_stubs(tmp_path_factory) -> Path:
    """Failing ``systemctl`` and ``sudo`` for the :func:`no_host_system` guard.

    Every command that reaches them is recorded in ``calls.log`` beside them,
    so a test that trips over the guard can see what it reached for.
    """
    stub_dir = tmp_path_factory.mktemp("system-stubs")
    script = (
        "#!/bin/sh\n"
        f'printf "%s\\n" "$(basename "$0") $*" >> "{stub_dir / "calls.log"}"\n'
        "exit 1\n"
    )
    for name in ("systemctl", "sudo"):
        stub = stub_dir / name
        stub.write_text(script)
        stub.chmod(0o755)
    return stub_dir


@pytest.fixture(autouse=True)
def no_host_system(system_command_stubs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The machine running the tests never sees a service command.

    Tests must not change the systemd of the computer they run on -- nor pop
    its authentication dialogs (``systemctl start`` of a unit the caller does
    not own asks for a password on a desktop) -- so every ``systemctl`` and
    ``sudo`` a test or the scripts under test reach goes to a failing stub
    first. The suites that need a service command fake it themselves (a bash
    function wins over the PATH); the Python side patches ``system.SYSTEMCTL``
    or ``subprocess``.
    """
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(system_command_stubs), os.environ["PATH"]])
    )


@pytest.fixture
def phrame_plugin(global_config: ConfigManager) -> Callable[[str], Plugin]:  # noqa: F811
    """Instantiate a phrame plugin folder with its committed configuration.

    The frame's own ``Filtering.randomize`` is set as the shipped config sets
    it: the engine defaults it to off (chronological order), which would leave
    the ordering plugin deferring in every test.
    """
    global_config.set("randomize", "1")

    def make(folder: str) -> Plugin:
        context = PluginContext(
            PLUGINS_DIR / folder,
            logging.getLogger(f"epiframe.plugins.{folder}"),
            global_config,
        )
        module = importlib.import_module(f"plugins.{folder}._plugin")
        return module.Plugin(context)

    return make
