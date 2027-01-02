"""SMB/NAS share configuration (``smb/phrame_smb/config.py``).

A :class:`ShareConfig` describes one CIFS share to mount. Everything that ends
up in a systemd unit name, a unit ``Options=`` string or a credentials file is
validated here, so a hostile or sloppy value can never turn into a shell or
unit injection -- the failure the legacy ``datasources/samba.py`` had (it
interpolated the password straight into an ``os.system`` command string).

The engine does **not** get a new source type for these: since engine patch
0025 a mounted share is one more *local folder*, appended to the engine's
``extra_local_paths`` as ``mount_point=label`` so that it becomes a source of
its own with its own events, while the primary folder keeps its name ``Local``.
ePiframe's local source already treats a missing/empty mount point as
"unavailable" (it keeps the index and restores the photos when the share is
mounted again), so the only job here is to produce the mount safely.

Whatever label the installer (``deploy/device/phrame-smb``) writes must not be
a name the engine reserves for a source of its own -- ``Local`` or ``Drive``.
Two sources of one name share their scan state, overwrite each other's scan
settings and remove each other's photos.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields

# characters safe in a CIFS option value, a hostname, a domain or an iocharset:
# no shell metacharacters, no unit-name escapes, no separators. Matched with
# fullmatch() so a trailing newline ("share\n") cannot slip through. These are
# the *protocol* values, ASCII by spec; a share's name and its mount point are
# real-world names and go through :func:`_safe_token` instead.
_SAFE = re.compile(r"[A-Za-z0-9._-]+")
# SMB protocol versions mount.cifs accepts
_SMB_VERSION = re.compile(r"(NT1|[23](\.\d+){0,2})")
# What a folder inside a share may carry beyond letters and digits: the
# punctuation real folder names use. Control characters, '%' (a systemd unit
# would read it as a specifier) and anything that could end the value stay out.
_FOLDER_EXTRA = " ._-'()&,@+#"


class ShareConfigError(ValueError):
    """A share configuration that cannot be used safely."""


def _require_safe(value: str, field: str) -> None:
    if not _SAFE.fullmatch(value):
        raise ShareConfigError(
            f"{field} {value!r} may only contain letters, digits, '.', '_' and '-'"
        )


def _safe_token(value: str) -> bool:
    """Whether ``value`` is a single safe component: letters of any script,
    digits, '.', '_' and '-'.

    A share's *name* and each folder of its *mount point* are real-world names
    (``Šumava``, ``Rodinné``), so letters of any script are allowed -- the same
    latitude the prefixpath folders below a share get. What stays out is what
    would break the places the value lands: a line break or control character
    (a systemd unit value or a credentials line ends there), a path separator,
    and the engine's ``extra_local_paths`` delimiters ',' (the list) and '='
    (the path=label split). An empty value is not a token.
    """
    return bool(value) and all(char.isalnum() or char in "._-" for char in value)


def _require_share(value: str) -> None:
    """Validate the share: its name, then the folders below it.

    The first path component is the share name and must be a plain safe token.
    The components after it are a *prefixpath* -- folders inside the share,
    which mount.cifs mounts as the root of the mount (``//host/share/photos``
    mounts ``photos``). Folder names are real-world names, so they may carry
    letters of any script, spaces and the punctuation above; what they may not
    carry is anything that could break the systemd unit the value lands in:
    line breaks and control characters, '%' (a specifier), path escapes, an
    empty or '.'/'..' component, or a leading/trailing space (the unit value
    is trimmed, so such a name would silently mount something else).
    """
    components = value.split("/")
    if not _SAFE.fullmatch(components[0]):
        raise ShareConfigError(
            f"share name {components[0]!r} may only contain letters, digits, '.', '_' and '-'"
        )
    for component in components[1:]:
        if not component or component in (".", ".."):
            raise ShareConfigError(f"share {value!r} has an empty or '.'/'..' folder")
        if component != component.strip(" "):
            raise ShareConfigError(
                f"folder {component!r} of share {value!r} starts or ends with a space"
            )
        for char in component:
            if char == " " or char.isalnum() or char in _FOLDER_EXTRA:
                continue
            raise ShareConfigError(
                f"folder {component!r} of share {value!r} may not contain {char!r}; "
                f"folders may only contain letters, digits, spaces and "
                f"{' '.join(repr(c) for c in sorted(set(_FOLDER_EXTRA)))}"
            )


@dataclass(frozen=True)
class ShareConfig:
    """One CIFS share to mount at ``mount_point``.

    ``user``/``password`` go into a ``0600`` credentials file, never onto a
    command line. Leave ``user`` empty (and ``password`` empty) for a guest
    share. ``uid``/``gid`` own the mounted files -- set them to the engine
    service user so it can read the photos.
    """

    name: str
    host: str
    share: str
    mount_point: str
    user: str = ""
    password: str = ""
    domain: str = ""
    uid: int | None = None
    gid: int | None = None
    iocharset: str = "utf8"
    smb_version: str | None = None
    extra_options: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _safe_token(self.name):
            raise ShareConfigError(
                f"name {self.name!r} may only contain letters, digits, '.', '_' and '-'"
            )
        _require_safe(self.host, "host")
        _require_share(self.share)
        self._require_mount_point()
        self._require_user()
        if "\n" in self.password or "\r" in self.password:
            raise ShareConfigError("password must not contain line breaks")
        if self.domain and not _SAFE.fullmatch(self.domain):
            raise ShareConfigError(f"domain {self.domain!r} is not safe")
        for label, value in (("uid", self.uid), ("gid", self.gid)):
            if value is not None and value < 0:
                raise ShareConfigError(f"{label} must not be negative")
        if not _SAFE.fullmatch(self.iocharset):
            raise ShareConfigError(f"iocharset {self.iocharset!r} is not safe")
        if self.smb_version is not None and not _SMB_VERSION.fullmatch(self.smb_version):
            raise ShareConfigError(f"smb_version {self.smb_version!r} is not a valid version")

    def _require_mount_point(self) -> None:
        if not self.mount_point.startswith("/"):
            raise ShareConfigError(f"mount_point {self.mount_point!r} is not an absolute path")
        components = self.mount_point.split("/")
        if ".." in components:
            raise ShareConfigError(f"mount_point {self.mount_point!r} is not a safe absolute path")
        if self.mount_point != "/" and self.mount_point.endswith("/"):
            raise ShareConfigError("mount_point must not end with '/'")
        # each folder of the path is a real-world name (``Šumava``), so letters of
        # any script are fine; the unit name this produces is escaped the way
        # systemd spells it (see ``unit.unit_name_stem``)
        for component in components:
            if component and not _safe_token(component):
                raise ShareConfigError(
                    f"mount_point {self.mount_point!r} may only contain letters, digits, "
                    f"'.', '_' and '-' in each folder"
                )

    def _require_user(self) -> None:
        # the credentials file is key=value per line; a newline or '=' in the
        # user would break (or poison) it
        if any(char in self.user for char in "\n\r="):
            raise ShareConfigError("user must not contain line breaks or '='")

    @property
    def source(self) -> str:
        """The CIFS source, ``//host/share``.

        Not the engine's *source name*: the share is indexed as a local folder
        of its own (see the module docstring), and the label given to it there
        must not be one the engine reserves -- ``Local``, ``Drive``.
        """
        return f"//{self.host}/{self.share}"

    @property
    def is_guest(self) -> bool:
        return not self.user

    @property
    def mount_unit_name(self) -> str:
        """The systemd ``.mount`` unit name for :attr:`mount_point`."""
        from .unit import unit_name_stem

        return unit_name_stem(self.mount_point) + ".mount"

    @property
    def automount_unit_name(self) -> str:
        """The systemd ``.automount`` unit name for :attr:`mount_point`."""
        from .unit import unit_name_stem

        return unit_name_stem(self.mount_point) + ".automount"

    @property
    def credentials_filename(self) -> str:
        return f"{self.name}.cred"

    def cifs_options(self) -> list[str]:
        """The ``mount.cifs`` ``-o`` options, excluding the credentials file.

        The caller adds ``credentials=<path>`` separately; the password is
        deliberately never part of this list, so it never reaches a command
        line (the legacy ``datasources/samba.py`` bug).

        The share is mounted **read-only** (``ro``, first): the frame only
        reads photos from a share and never writes to it — the converted
        copies live in the engine's pre-convert cache (ADR 0015/0016).
        ``extra_options`` are appended after ``ro``, so an explicit ``rw``
        there can still lift the default (mount.cifs: for conflicting
        options the last one wins).
        """
        options = ["ro", f"iocharset={self.iocharset}"]
        if self.is_guest:
            # an anonymous share: ask for a guest session outright. Without it
            # mount.cifs logs in as the user running the mount (root here) with
            # an empty password and only works if the server happens to map that
            # to a guest; ``guest`` is the option that says "anonymous" itself.
            options.append("guest")
        else:
            options.append(f"uid={self.uid if self.uid is not None else 0}")
            options.append(f"gid={self.gid if self.gid is not None else 0}")
        if self.smb_version:
            options.append(f"vers={self.smb_version}")
        options.extend(self.extra_options)
        return options

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ShareConfig:
        """Build from a mapping; missing optional keys fall back to defaults."""
        known = {field.name for field in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise ShareConfigError(f"unknown share options: {sorted(unknown)}")
        required = ("name", "host", "share", "mount_point")
        missing = [key for key in required if not data.get(key)]
        if missing:
            raise ShareConfigError(f"missing required share options: {missing}")
        options = dict(data)
        if isinstance(options.get("extra_options"), str):
            options["extra_options"] = tuple(str(options["extra_options"]).split())
        return cls(**options)  # type: ignore[arg-type]
