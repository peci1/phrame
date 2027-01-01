"""Run the pre-convert watcher on its own: ``python -m phrame_preconvert``.

The engine service runs the watcher as a background thread (the plugin's
``service_thread``). A deployment that gives the watcher its own service — its
own restart policy and its own scheduling priority, so the conversions never
compete with the photo change — sets the plugin's ``in_service`` to ``0`` and
runs this module instead (the unit is ``phrame-preconvert.service``, run nice
so a conversion yields the CPU to the photo change).

Everything else is the same watcher: same configuration, same cache, same
conversion records. The one thing the standalone host cannot see from outside
the service process is the frame's in-process busy state, so ``busy`` is
derived from the PID file the service holds while a photo change
(``epiframe prepare``, run by the service as a subprocess or by hand) is in
progress.
"""

from __future__ import annotations

import signal
import sys
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from epiframe.config import paths
from epiframe.config.manager import ConfigManager
from epiframe.core.logs import get_logger, setup_logging
from epiframe.core.pidfile import holder_runs
from epiframe.plugins.manager import PluginManager

if TYPE_CHECKING:
    from ._plugin import WatchHost

FOLDER = "phrame_preconvert"


class StandaloneHost:
    """What the watcher needs from its host, outside the service process."""

    def __init__(self, config: ConfigManager, plugins: PluginManager) -> None:
        self.config = config
        self.plugins = plugins

    @property
    def busy(self) -> bool:
        """Whether the frame is changing the photo now.

        The service's photo changes run ``epiframe prepare`` as a subprocess
        holding the PID file, so ``holder_runs`` sees them (and manual runs
        too); the service's own brief display refresh after a change is not
        visible here, and the watcher yields between photos anyway.
        """
        return holder_runs(self.config.get("pid_file"))


def main() -> int:
    """The watcher loop as a standalone process; the exit code of the unit."""
    try:
        config = ConfigManager(paths.CONFIG_FILE, paths.CONFIG_FILE_DEFAULT)
    except Exception as error:
        print(f"Error loading {paths.CONFIG_FILE}: {error}", file=sys.stderr)
        return 1
    setup_logging(config.get("log_files"))
    # under the ``epiframe`` tree: setup_logging configures that logger only,
    # and a logger outside it drops its INFO lines (the startup message once
    # never reached the journal)
    log = get_logger("phrame_preconvert")

    plugins = PluginManager(paths.PLUGINS_DIR, config)
    # the manager loads the plugin from its folder (``_plugin.py``) as its own
    # module, so find the watcher by folder name rather than by class identity
    watcher = next((p for p in plugins.plugins if p.folder == FOLDER), None)
    if watcher is None:
        log.error("The %s plugin is not installed in %s", FOLDER, paths.PLUGINS_DIR)
        return 1
    if not watcher.enabled:
        log.error("The %s plugin is disabled (is_enabled = 0)", FOLDER)
        return 1

    stop = threading.Event()

    def _request_stop(signum: int, frame: object) -> None:
        log.info("Stopping after the current pass...")
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, _request_stop)

    log.info("Starting the pre-convert watcher (its own service)")
    # the manager loads the plugin from its folder as its own module, so the
    # instance is not this package's Plugin class (same code, different
    # module object); cast past the base type to reach its run()
    run: Callable[[WatchHost, threading.Event], None] = cast("Any", watcher).run
    run(StandaloneHost(config, plugins), stop)
    log.info("Pre-convert watcher stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
