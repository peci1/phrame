"""Development-time marker package.

On the frame the engine's ``PluginManager`` binds the plugin directory
synthetically as the package ``plugins``; on the host this ``__init__.py``
makes ``plugins`` a real package so pytest and mypy see exactly the same
module layout (the plugins' relative imports, e.g. ``from
..phrame_common import ...``, resolve identically in both worlds). The build
does not ship this file — the engine's own binding wins on the device.
"""
