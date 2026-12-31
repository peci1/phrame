"""Entry point: ``python -m provision.phrame_provision`` (phrame-provision.service).

Runs the provisioning state machine over :class:`~.ops.LinuxOperations` once
and exits: 0 when the frame ends up with a network (or already had one), 1
when provisioning gave up -- in which case the access point is taken down
again so the frame does not sit in AP mode, and the engine (ordered after
this unit) takes the panel over. On success the unit disables itself (ADR
0005): Wi-Fi changes after first provisioning go through the engine's web UI,
so there is no standing root service.

``--force-ap`` skips the network check and raises the access point anyway --
for testing the portal flow on a frame that already has Wi-Fi (the frame will
drop its network for the duration; submitting the same credentials through
the portal brings it back).

``--manual`` is the re-provisioning mode (the Wifi key / ``phrame-ap``): it
forces the access point *and* leaves this unit enabled -- a manual run is not
first boot, so the unit must stay armed for the next one. The caller
(``phrame-ap``) stops the slideshow first so the QR owns the panel.
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys

from .ops import LinuxOperations
from .state import Provisioner, State

logger = logging.getLogger("phrame_provision")

UNIT = "phrame-provision.service"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="phrame first-boot Wi-Fi provisioning")
    parser.add_argument(
        "--force-ap",
        action="store_true",
        help="raise the access point even when a network is connected (testing)",
    )
    parser.add_argument(
        "--manual",
        action="store_true",
        help=(
            "re-provisioning mode: force the access point and keep this unit "
            "enabled (the Wifi key / phrame-ap)"
        ),
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="phrame-provision: %(message)s",
        stream=sys.stderr,
    )

    ops = LinuxOperations(force_ap=args.force_ap or args.manual)
    result = Provisioner(ops).run()

    if result is State.DONE:
        # ADR 0005: provisioning is complete, the unit steps aside. A manual
        # run is not first boot, so it leaves the unit enabled for the next one.
        if not args.manual:
            try:
                subprocess.run(["systemctl", "disable", UNIT], check=False, capture_output=True)
            except OSError as error:
                logger.warning("could not disable %s: %s", UNIT, error)
        return 0

    # FAILED: the owner gave up or the portal timed out. Leave no access
    # point behind; the engine takes the panel over.
    logger.error("provisioning failed; taking the access point down")
    try:
        ops.teardown_ap()
    except Exception:  # noqa: BLE001 - cleanup must not mask the failure
        logger.exception("could not tear the access point down")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
