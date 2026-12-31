"""CIFS credentials files (``smb/phrame_smb/credentials.py``).

``mount.cifs`` reads the SMB username/password from a ``key=value`` file
instead of the command line. This module writes that file atomically with
``0600`` permissions, so the password is never visible in ``ps``, the shell
history or the unit files -- exactly the leak the legacy
``datasources/samba.py`` had (it put ``password='...'`` into an ``os.system``
string).

The file lives outside the repo (typically ``/etc/phrame/smb/``) and is never
committed; ``write_credentials`` refuses to overwrite an existing file unless
asked, so a stray run cannot clobber a working secret by accident.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path


def credentials_content(user: str, password: str, domain: str = "") -> str:
    """The ``mount.cifs`` credentials file content for a share."""
    lines = [f"username={user}", f"password={password}"]
    if domain:
        lines.append(f"domain={domain}")
    return "\n".join(lines) + "\n"


def write_credentials(
    path: Path, user: str, password: str, domain: str = "", *, overwrite: bool = False
) -> None:
    """Write the credentials file at ``path`` with ``0600`` permissions.

    The write is atomic (a temp file in the same directory, ``fsync``, then
    ``os.replace``), so a power cut never leaves a half-written secret. Raises
    :class:`FileExistsError` when ``path`` exists and ``overwrite`` is false.
    """
    content = credentials_content(user, password, domain)
    path = Path(path)
    if path.exists() and not overwrite:
        raise FileExistsError(f"refusing to overwrite existing credentials file {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp creates the temp file 0600 in the target directory; fsync the
    # data before the rename so the secret is on stable storage atomically.
    fd, temp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".cred-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, path)
    except BaseException:
        # never leave the plaintext secret behind on a failure
        with contextlib.suppress(OSError):
            os.unlink(temp_name)
        raise
    # os.replace keeps the temp file's 0600, but be explicit in case the
    # destination existed with looser permissions on some filesystems.
    os.chmod(path, 0o600)
