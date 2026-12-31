"""phrame power-switch product layer (FR-12).

Graceful shutdown on the power switch: :mod:`phrame_power.switch` holds the
tested debounce/hold decision, :mod:`phrame_power.daemon` the polling loop and
``__main__`` the RPi.GPIO wiring. See ``docs/adr/`` for the shutdown design.
"""
