"""Shared pure-logic modules of the phrame plugins.

This folder is **not a plugin** (the engine loads only folders with
``_plugin.py``); the build installs it next to the plugins so they can import
it as ``..phrame_common`` (sibling package, see ``docs/architecture.md``).

Everything here is pure Python without an ``epiframe`` import, so it is
unit-testable on the development host.
"""
