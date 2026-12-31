"""``paths.RUNTIME_DIR`` out of systemd's ``RUNTIME_DIRECTORY``.

systemd joins several ``RuntimeDirectory=`` entries of a unit into one
colon-separated list, and the frame's engine unit keeps a tmpfs of its own
beside the engine's, so the variable the engine reads is a list -- it must
pick its own entry out of it instead of writing ``status.json`` into a path
that cannot exist.
"""

import importlib
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from epiframe.config import paths


@pytest.fixture
def reload_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Callable[[str | None], object]]:
    """Reload ``paths`` with ``RUNTIME_DIRECTORY`` set (or unset), and restore
    the pristine module afterwards so the rest of the suite sees the default."""

    def apply(value: str | None) -> object:
        if value is None:
            monkeypatch.delenv(paths.RUNTIME_DIR_ENV, raising=False)
        else:
            monkeypatch.setenv(paths.RUNTIME_DIR_ENV, value)
        return importlib.reload(paths)

    yield apply
    monkeypatch.delenv(paths.RUNTIME_DIR_ENV, raising=False)
    importlib.reload(paths)


def test_a_single_runtime_dir_is_the_run_dir(reload_paths) -> None:
    module = reload_paths("/run/epiframe")
    assert Path("/run/epiframe") == module.RUNTIME_DIR
    assert module.STATUS_FILE == "/run/epiframe/status.json"


def test_the_own_runtime_dir_wins_out_of_a_list(reload_paths) -> None:
    """The frame's unit names a tmpfs of its own beside the engine's; the
    engine publishes into its own entry, not the first one."""
    module = reload_paths("/run/phrame-engine:/run/epiframe")
    assert Path("/run/epiframe") == module.RUNTIME_DIR


def test_the_first_entry_wins_when_the_own_dir_is_absent(reload_paths) -> None:
    module = reload_paths("/run/custom:/run/other")
    assert Path("/run/custom") == module.RUNTIME_DIR


def test_the_default_when_nothing_is_set(reload_paths) -> None:
    """Outside systemd the variable is empty: the upstream default keeps
    working (upstream's own test suite starts the daemon this way)."""
    module = reload_paths(None)
    assert Path(paths.DEFAULT_RUNTIME_DIR) == module.RUNTIME_DIR
    assert f"{paths.DEFAULT_RUNTIME_DIR}/status.json" == module.STATUS_FILE
