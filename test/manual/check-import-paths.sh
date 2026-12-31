#!/usr/bin/env bash
#
# Do the shipped modules import the way the frame installs them?
#
# Why this exists: pytest puts the repository root on sys.path (test/__init__.py
# makes it the rootdir's parent), so a unit test can never notice that a module
# installed somewhere else cannot be imported *there*. deploy/device/setup.sh
# installs the daemon trees under /opt/phrame/src, the plugin library under
# /opt/phrame/plugins and links the latter into the former, and gives the daemons
# PYTHONPATH=/opt/phrame/src -- that is the whole world they see. This script
# rebuilds that layout in a temporary directory and imports every module of every
# daemon package under it, with `python -P` so the checkout does not leak onto
# sys.path and hide a break. The failure it was written for: the web UI's
# `from plugins.phrame_common.focus import ...`, which no test could catch because
# in a test the plugins sit right next to the webui package.
#
# It then repeats the exercise the way the *engine* sees the plugins: the daemon
# trees come off sys.path and `plugins` is bound to the plugins folder itself, as
# epiframe.plugins.manager does. A plugin that imports a daemon package works in a
# test and breaks on the frame; this catches that too.
#
# Run it from anywhere -- it needs nothing but a Python 3.11 interpreter (the
# repository's .venv when present, else python3 from PATH; $PYTHON overrides):
#
#     bash test/manual/check-import-paths.sh
#
# A module that needs a library only the device's interpreter provides (RPi,
# evdev, PIL, segno, ...) is reported as skipped, not as a failure: this checks
# *our* trees, not the OS packages. The exit status is non-zero when a module
# cannot be imported because one of ours is missing from the path it was given.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

if [[ -z "${PYTHON:-}" ]]; then
    if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
        PYTHON="${REPO_ROOT}/.venv/bin/python"
    else
        PYTHON="$(command -v python3)"
    fi
fi

WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT

# What the install provides, by name: a module that cannot import one of these is
# a break of ours, not a missing OS package. Listed here rather than read back
# from the tree below, so that a folder which failed to be linked still counts.
DAEMONS=(input power provision smb webui)
SHIPPED=("${DAEMONS[@]}" plugins touchphat cap1xxx)

# The layout setup.sh installs, minus the parts that need root.
install -d "${WORK}/src" "${WORK}/plugins"
for daemon in "${DAEMONS[@]}"; do
    if [[ -d "${REPO_ROOT}/${daemon}" ]]; then
        cp -a "${REPO_ROOT}/${daemon}" "${WORK}/src/"
    fi
done
for plugin in "${REPO_ROOT}"/plugins/*/; do
    SHIPPED+=("$(basename "${plugin}")")
    cp -a "${plugin}" "${WORK}/plugins/"
done
# The TPhat hardware libraries, as top-level modules on the daemons' path.
if [[ -d "${REPO_ROOT}/deploy/vendor" ]]; then
    cp -a "${REPO_ROOT}/deploy/vendor/touchphat" "${WORK}/src/"
    install -m 0644 "${REPO_ROOT}/deploy/vendor/cap1xxx.py" "${WORK}/src/cap1xxx.py"
fi
# The plugins where the daemons can import them (setup.sh links them in).
ln -sfn "${WORK}/plugins" "${WORK}/src/plugins"
find "${WORK}" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true

# PYTHONPATH is the daemons' whole world: setup.sh's drop-in gives them nothing
# else, and `-P` keeps the checkout off sys.path so a break cannot hide.
SHIPPED="${SHIPPED[*]}" PYTHONPATH="${WORK}/src" \
    "${PYTHON}" -P - "${WORK}/src" "${WORK}/plugins" <<'CHECK'
"""Import every shipped module under the paths the frame actually gives it."""

import importlib
import importlib.machinery
import importlib.util
import os
import sys
from pathlib import Path

src, plugins = Path(sys.argv[1]), Path(sys.argv[2])

# A missing one of these is our own break; anything else is a library the device's
# interpreter has and this one may not (RPi, evdev, PIL, segno, ...).
shipped = set(os.environ["SHIPPED"].split())

failures: list[str] = []
raised: list[str] = []
skipped: list[str] = []


def modules(root: Path, prefix: str = "", skip: tuple[str, ...] = ()) -> list[str]:
    """The importable name of every module under ``root``."""
    names = []
    for top in sorted(path for path in root.iterdir() if path.name not in skip):
        if top.is_file():
            if top.suffix == ".py":
                names.append(prefix + top.stem)
            continue
        for path in sorted(top.rglob("*.py")):
            parts = list(path.relative_to(top).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            names.append(prefix + ".".join([top.name, *parts]))
    return names


def check(name: str) -> str:
    """Import ``name``; report how it went (ok / fail / skip / raised)."""
    try:
        importlib.import_module(name)
    except ModuleNotFoundError as error:
        if (error.name or "").split(".")[0] in shipped:
            failures.append(f"{name}: {error.name!r} is one of ours, not on the path")
            return "fail"
        skipped.append(f"{name}: needs {error.name!r}")
        return "skip"
    except ImportError as error:  # a name missing from a module that did import
        if any(item in str(error) for item in shipped):
            failures.append(f"{name}: {error}")
            return "fail"
        skipped.append(f"{name}: needs {error}")
        return "skip"
    except SystemExit as error:  # cap1xxx gives up when python3-smbus is missing
        skipped.append(f"{name}: gave up without its hardware library ({error})")
        return "skip"
    except Exception as error:  # a module that does something when imported
        raised.append(f"{name}: {type(error).__name__}: {error}")
        return "?!"
    return "ok  "


print(f"== the daemons' path: {src}")
for name in modules(src, skip=("plugins",)):  # the plugins are the engine's, checked below
    print(f"  {check(name)} {name}")

# The engine's view: no daemon trees, `plugins` bound to the plugins folder.
sys.path[:] = [entry for entry in sys.path if entry != str(src)]
sys.modules.pop("plugins", None)
spec = importlib.machinery.ModuleSpec("plugins", None, is_package=True)
spec.submodule_search_locations = [str(plugins)]
sys.modules["plugins"] = importlib.util.module_from_spec(spec)

print(f"== the engine's view of the plugins: {plugins}")
for name in modules(plugins, "plugins."):
    print(f"  {check(name)} {name}")

for item in (*failures, *raised, *skipped):
    print(item)
print(f"{len(failures)} failed, {len(raised)} raised, {len(skipped)} skipped")
sys.exit(1 if failures else 0)
CHECK