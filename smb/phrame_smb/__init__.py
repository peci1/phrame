"""phrame SMB/NAS mount configuration (product layer, not an engine plugin).

Mounting a CIFS share needs root, so this is **not** an ePiframe plugin (the
engine runs unprivileged) and it is **not** a new photo source: ePiframe's
local-folder source already indexes a mount point and degrades gracefully when
the share is not mounted. This package produces the mount safely -- a
``0600`` credentials file and a systemd ``.mount``/``.automount`` unit pair --
which the deployment installs; see ``docs/adr/0015-smb-source.md``.
"""

from .config import ShareConfig, ShareConfigError
from .credentials import credentials_content, write_credentials
from .unit import automount_unit, mount_unit, unit_name_stem

__all__ = [
    "ShareConfig",
    "ShareConfigError",
    "automount_unit",
    "credentials_content",
    "mount_unit",
    "unit_name_stem",
    "write_credentials",
]
