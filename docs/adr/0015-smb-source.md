# 0015 — SMB/NAS source: generated mount units, not an engine plugin

- Status: Accepted (2026-12-25)

## Context

A NAS SMB/CIFS share must become a photo source (FR-1/FR-2). Two facts shape
the design:

1. **Mounting needs root.** The engine runs as an unprivileged service user, so
   it cannot (and should not) mount shares itself. An ePiframe *plugin* runs
   in that unprivileged process and therefore cannot be the mount manager.
2. **ePiframe's local source already handles mount points.** Its
   `LocalSource` indexes a folder recursively and treats a missing/empty mount
   point as *unavailable*: it keeps the index and the shown flags, and restores
   the photos when the share is mounted again (`sources/local.py`). So no new
   photo-source code is needed — an operator points the local source at the
   mount point.

The legacy `datasources/samba.py` is the anti-pattern to avoid: it ran
`sudo mount -t cifs ... -o username='...',password='...'` through `os.system`,
putting the password in the process list and shell history and inviting shell
injection.

## Decision

`smb/phrame_smb/` is a **product-layer package, not an engine plugin and not a
new source**. It produces the mount configuration safely; the deployment
installs it:

- `config.py` — `ShareConfig` with strict validation (only `[A-Za-z0-9._-]` in
  unit-name/option components, safe absolute mount points, no newlines in
  secrets), so nothing can become a shell/unit injection.
- `credentials.py` — the SMB username/password go into a `0600` credentials
  file (atomic write, `fsync`, overwrite guard), referenced by `credentials=`
  — never placed on a command line or in a unit.
- `unit.py` — a native systemd `.mount` unit (`Type=cifs`, `What=//host/share`,
  `Where=<mount_point>`, `Options=` with `credentials=`/`uid`/`gid`/`iocharset`/
  `vers`). It can also generate a companion `.automount` unit (mount on first
  access), but the phone-facing installer deliberately installs the `.mount`
  alone — see the amendment below.
- The share is mounted **read-only** (`ro`, the first option): the frame only
  reads photos from the share and never writes to it — the converted copies
  live in the engine's pre-convert cache (ADR 0016). `extra_options` are
  appended after `ro`, so an explicit `rw` there can still lift the default.

The engine's local-folder source is then pointed at `mount_point` (via the web
UI or ansible) and does the rest.

Since engine patch `0025-multiple-local-folders` the share is not folded into
the primary folder but appended to `extra_local_paths` as `mount_point=label`:
it becomes a source of its own, with its own events, and one dead share cannot
degrade the frame's other photos. **The label must not be a name the engine
reserves for a source of its own (`Local`, `Drive`)** — two sources of one name
share their scan state, overwrite each other's scan settings and remove each
other's photos. The engine falls back to the folder's whole path for such a
name; the installer (`deploy/device/phrame-smb`) derives its label from the
share name and must not produce a reserved one.

## Amendment (2026-12-29): shares added and removed from the phone

Step 3 wires this package to the Sources tab: `deploy/device/phrame-smb` is
the root helper (one sudoers line, the password on stdin, JSON on stdout) and
`webui/phrame_webui/shares.py` its caller. Four decisions refine the Decision
above.

**The helper does not write the engine's config.** The engine owns
`config.cfg`: it re-renders the file from its in-memory template on every
settings save, and its cached config (patch `0017`) would not see a write made
behind its back. So `phrame-smb` *reports* the new entry — the `add` result
carries `entry: "mount_point=label"` — and `shares.py` appends it (and removes
it again on deletion) through the engine's own `GET`/`PATCH /api/settings`, the
seam the slide interval already uses. One owner per file stays one owner.

**No automount for phone-added shares.** The original decision paired the
`.mount` with a `.automount` ("nofail" in practice: the mount happens on first
access). For a share the owner adds from the phone the installer does the
opposite: it installs the `.mount` alone — started at boot with a bounded
attempt (`TimeoutSec=` in `[Mount]`) — and deletes any leftover `.automount`.
A hanging mount on an unreachable host **blocks** whatever first touches the
path, including the engine's background indexer, while a mount that simply
failed leaves an *empty folder*, which the local source handles as
"unavailable" without hanging. `unit.py` still generates automount units for
an operator who wants on-demand mounting; `install.add` removes them.

**A share whose settings write failed is taken back.** `shares.py` installs
the share first and appends the engine entry second. If the append is refused
— the engine is down, or it refuses the value — the share is removed again,
because a mounted share with no config entry is invisible in the UI and the
owner could never remove it. The reported error names both failures, and if
the rollback itself fails the message says so instead of pretending success.

**Adding a Drive folder needs the key on the frame.** The Drive form goes
through the same settings seam, and `test/contract/test_drive_folders.py` pins
the two engine rules it depends on. Removing the last folder writes
`{"drive_folders": "", "use_drive": 0}` in one change, because the engine
validates a changed entry even while its dependency is off and refuses an
empty list on its own ("drive_folders configuration entry is missing!"). And
turning `use_drive` on also validates `drive_key_file`, which must name an
existing file: on a frame with no Drive key installed, adding a folder is
refused with the engine's own message. The page shows it — the right answer —
but the owner must put the key on the frame first.

**A phone-supplied mount point must stay under `/mnt/phrame`.** The Sources tab
offers an optional mount-point field, and that value reaches the root helper,
which writes a unit for it. The web UI has no login — the owner chose the open
LAN — so an unrestricted value would let anyone on the network mount a share of
their own over `/etc` or over the engine's files and shadow them with content
they choose. `ShareConfig` keeps the value a safe *path*; `shares.py` keeps it
inside the frame's own mount directory (`checked_mount_point`), which is all a
share ever needs. An operator who wants another place still writes the
configuration by hand — the path that does not go through an unauthenticated
request.

## Consequences

- No root daemon: systemd owns the mount lifecycle (ordering after the network;
  a bounded boot attempt for the shares the phone adds — see the amendment).
- The password never appears in `ps`, unit files, the config repo or the shell
  history — only in a `0600` file outside the repo.
- `uid`/`gid` are set to the engine service user so it can read the photos.
- Read-only is a product invariant, not just a default: nothing in the frame
  writes to the share, so the family's photos cannot be modified or corrupted
  by the frame (a power cut during a conversion cannot touch the source).
- Stale/hung-mount recovery (a hung CIFS mount needs a forced unmount) is a
  deliberate follow-up: the automount (an operator option, not what the phone
  installs) covers the common "NAS was off" case; a health-check timer can be
  added later if hung mounts prove real in the field.
- Rejected: an engine plugin (cannot mount unprivileged), a root daemon
  (systemd already does this), an fstab line (less testable, mixes concerns).
- This supersedes the plan's `plugins/phrame_smb` placement: mounting is
  privileged infrastructure, so it lives in the product layer next to `power/`
  and `provision/`.