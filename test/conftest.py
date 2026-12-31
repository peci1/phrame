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
