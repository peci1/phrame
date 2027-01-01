"""phrame_preconvert — converts every indexed photo ahead of time, in the
background, so showing a photo triggers no computation at all.

The service converts the photo it is about to show on every change; on a Zero W
that takes seconds, so next/prev feel sluggish and browsing the photos is a
chore. This plugin converts the photos into the pre-convert cache
(:mod:`epiframe.update.precache`, engine patch 0005) while the frame is idle.
A cache entry is the **final display file**: the ImageMagick conversion with
the caption (the plugins' ``postprocess_photo`` — this is where the phrame
caption is burned in) and the tiles already put on it, as a JPEG. Showing a
pre-converted photo is then a hard link of that file into the display file —
no fetch, no conversion, no composition: a photo change is a file link, well
under a second, whatever the source.

Every photo of every source goes through it: the local folder (an SMB/NAS share
arrives as a mounted local folder, ADR 0015), Google Drive (the original is
downloaded to convert, then removed) and any plugin source (its ``fetch_photo``
hook). The watcher walks the engine's photo index — the same photos the service
picks from — so it stays in step with what is configured.

The watcher is a ``service_thread`` of the ePiframe service; with
``in_service = 0`` a deployment runs it as its own service instead (``python
-m phrame_preconvert``, the ``phrame-preconvert`` unit — its own restart
policy and priority, so the conversions never compete with the photo change).
It converts what is not in the cache yet, keeps the cache under its quota and
**records what it made of every photo in the index** (``conversion_status``,
engine patch 0006):
converted — under which conversion — or failed, with the reason (too large a
resolution, an unreadable file, an unreachable share). The engine picks only
the converted photos, so a photo change never converts; a failed photo is not
retried (until its file changes). A failed record is a fact about the photo;
an error of the machine (out of memory, the OOM killer, a loader failure, a
service restart that SIGTERMs convert) records nothing — the photo stays
not-yet-converted and a later pass retries it (the bench's OOM loop once
recorded 968 healthy photos as failed this way).
It works across reboots and power cuts: the cache is on disk, the records are
in SQLite, every pass converts only what is missing, a conversion stopped
midway leaves no half-ready entry (the engine patch writes atomically) and a
cache of an older layout is wiped once. It yields while the service changes
the photo (the service's ``Frame.busy``, or — on its own — the PID file the
service holds while a photo change runs), so it never competes with the
slideshow for the single CPU, and it converts the newest photos first — they
are the ones to show soonest.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import signal
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from epiframe.config.property import ConfigProperty, PropertyType
from epiframe.photos.index import CONVERTED, FAILED, PhotoIndex, photo_time
from epiframe.photos.model import Photo
from epiframe.photos.selection import Selection
from epiframe.plugins.base import Plugin as PluginBase
from epiframe.plugins.manager import PluginManager
from epiframe.processing.imagemagick import ConvertSettings, ImageMagick
from epiframe.sources.drive import DRIVE_SOURCE, DriveSource
from epiframe.update import precache
from epiframe.update.sources import drive_source

from ..phrame_common.roots import local_roots, root_of

if TYPE_CHECKING:
    from typing import Protocol

    from epiframe.config.manager import ConfigManager
    from epiframe.config.property import ValueSource
    from epiframe.service.frame import Frame

    class WatchHost(Protocol):
        """What the watcher needs from its host: the engine service's ``Frame``,
        or — running as its own service (``__main__.py``) — a standalone host
        that derives ``busy`` from the PID file the service holds."""

        config: ConfigManager
        plugins: PluginManager

        @property
        def busy(self) -> bool: ...


# ``ctypes`` is stdlib, but its ``_ctypes`` extension is optional at build
# time: a CPython built without the libffi headers has none (the bench's 3.11
# was built that way). A plugin must never fail to load over an optional
# module, so the import is guarded -- without it the conversions simply run
# without the eager trim.
try:
    import ctypes
except ImportError:
    ctypes = None  # type: ignore[assignment]

# The conversions themselves run in forked children (their image buffers die
# with them), so this trim is a precaution for what the service process still
# allocates per photo (index writes, the display's fallback conversion).
# ``malloc_trim`` walks the arenas and gives the free space at the top of the
# heap back to the OS. ``None`` where the C library does not provide it (e.g.
# musl) or where the interpreter has no ``_ctypes`` (the bench's CPython was
# built without the libffi headers): the conversions still work, the memory
# just is not returned as eagerly. Verified on the bench: trim alone could
# not hold the heap — RSS grew ~30 MB/min with it enabled and the frame was
# headed for the OOM killer again — which is why the conversion moved to a
# child process (ADR 0016).
_libc: Any = None  # kept alive: the function pointer below needs its handle
_malloc_trim: Any = None
if ctypes is not None:
    try:
        _libc = ctypes.CDLL("libc.so.6")
        _malloc_trim = _libc.malloc_trim
        _malloc_trim.argtypes = [ctypes.c_size_t]
    except (OSError, AttributeError):
        _libc = None
        _malloc_trim = None


# The errors of a machine under pressure, not of a photo: the exec of convert
# ran out of memory, the OOM killer took it, the loader could not map it, or
# ImageMagick itself ran out of memory mid-conversion. During the bench's OOM
# loop these recorded 968 healthy photos as failed, and "a failed photo is
# never retried" then excluded them for good. A transient error records
# nothing: the photo stays not-yet-converted and a later pass retries it, so
# once the memory is back it converts like any other photo. Everything else
# (a broken file, an unsupported format, a resolution too large) is a fact
# about the photo: recorded as failed, retried only when its file changes.
_TRANSIENT_MARKERS = (
    "cannot allocate memory",  # ENOMEM on the exec of convert
    "[errno 12]",  # the same, whatever wording the message uses
    "insufficient memory",  # ImageMagick ran out mid-conversion
    "out of memory",
    "std::bad_alloc",
    "failed to map segment",  # the loader: no address space left
    "resource temporarily unavailable",  # EAGAIN on fork/exec
    "cannot fork",
    "the conversion child died",  # the forked converter crashed: a machine fault
    "the conversion child exceeded",  # a hung converter: a machine fault
    # ImageMagick's own time limit: on a loaded Zero W a healthy photo can need
    # longer than it while the watcher refills the cache, and "this photo takes
    # too long" says nothing about it (verified on the frame: a Mallorca photo
    # timed out after 600 s and was excluded for good)
    "timed out after",
)


# The engine reports a convert that exited nonzero with empty stderr as
# "<tool>: exit code <n>" -- no decoder diagnostics. Every photo-level failure
# ImageMagick detects writes to stderr (a corrupt file, a missing delegate, an
# unreadable image), so a bare exit code means convert was killed from outside:
# a service restart SIGTERMs it and ImageMagick exits with status 15 (verified
# on the bench -- a healthy photo, convert SIGTERM'd mid-conversion, recorded
# as a permanent failure), and fatal signals arrive as negative codes (the OOM
# killer's -9, a segfault's -11). Such a failure says nothing about the photo:
# transient, retried on a later pass.
_BARE_EXIT_CODE = re.compile(r": exit code -?\d+$")


def _work_name(photo: Photo) -> str:
    """The file name a remote original is downloaded under: this photo's, in
    this process.

    The downloads share one folder (``.work`` in the cache), so a fixed name
    lets one conversion delete the file another is still reading -- which is how
    healthy Drive photos ended up failing with "unable to open image"
    (observed while two engine services converted at once). The photo's own id
    keeps the photos apart and the process id the processes.
    """
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{photo.source}-{photo.id}")[-80:]
    return f"{os.getpid()}-{safe}"


def _transient(error: BaseException) -> bool:
    """Whether ``error`` is the machine -- or this plugin's own cache -- rather
    than a fact about the photo being converted.

    A missing path under the cache is ours, never the photo's: the watcher
    downloads a remote original into ``.work`` and writes the conversion into
    the entry's own folder, so a folder that vanished mid-conversion (a second
    process converting at once, a layout wipe) fails the conversion and says
    nothing about the photo. Recognised by the cache's own path rather than a
    list of folder names. Verified on the frame: eleven healthy Drive photos and
    one Mallorca photo that merely needed longer than ImageMagick's limit were
    all recorded as permanently failed -- and "a failed photo is never retried"
    then excluded them for good.
    """
    text = f"{type(error).__name__}: {error}".lower()
    return (
        any(marker in text for marker in _TRANSIENT_MARKERS)
        or bool(_BARE_EXIT_CODE.search(text))
        # a missing path under our own cache: our folder, not the photo's
        or f"{precache.cache_dir()}".lower() in text
    )


# how long the conversion child may run before the watcher kills it: the
# conversion itself is bounded by ImageMagick's own timeout (600 s in the
# engine), this only catches a child that hung somewhere else
CHILD_TIMEOUT = 900.0


class Plugin(PluginBase):
    name = "phrame pre-convert"
    author = "Martin Pecka"
    description = "Convert the photos ahead of time so switching shows them with no computation"
    site = "https://github.com/peci1/phrame"
    info = "GPL-3.0-or-later; part of the phrame product layer"
    requires = "2.5"

    def settings(self) -> list[ConfigProperty]:
        return [
            *super().settings(),
            ConfigProperty("in_service", PropertyType.BOOLEAN, reset_needed=True),
            ConfigProperty("poll_seconds", PropertyType.INTEGER, min_value=5),
            ConfigProperty("quota_mb", PropertyType.INTEGER, min_value=0),
        ]

    def service_thread(self, frame: Frame, stop: threading.Event) -> None:
        """Convert the indexed photos into the cache, pass after pass.

        The engine service starts this thread for every enabled plugin. With
        ``in_service = 0`` the deployment runs the watcher as its own service
        instead (``python -m phrame_preconvert``, the ``phrame-preconvert``
        unit); this thread then returns at once, so the two never convert the
        same photo twice.
        """
        if not bool(self.config.getint("in_service")):
            self.logger.info(
                "Not running in the service: the watcher has its own service (in_service = 0)"
            )
            return
        self.run(frame, stop)

    def run(self, host: WatchHost, stop: threading.Event) -> None:
        """The watcher loop: one pass now, then one every ``poll_seconds`` —
        in the service's thread or on its own (``__main__.py``)."""
        while not stop.is_set():
            try:
                self._pass(host, stop)
            except Exception as error:  # a bad pass must not end the watcher
                self.logger.error(f"Pre-convert pass failed: {error}")
                self.report_problem(f"Pre-conversion failed: {error}")
            else:
                self.report_success()
            if stop.wait(self.config.getint("poll_seconds")):
                return

    def _pass(self, host: WatchHost, stop: threading.Event) -> None:
        """One pass: convert every indexed photo that is not converted yet and
        record what happened to each of them — converted (under which
        conversion) or failed (why) — so the engine picks only the converted
        ones and a failed photo is not retried. A transient machine error (out
        of memory) records nothing: the photo is retried on a later pass."""
        config = host.config
        plugins = host.plugins
        # the folders the engine indexes in place, keyed by source (engine patch
        # 0025 gives every one of them its own source): a photo of one of them is
        # read in place and may still be being copied, which is what the
        # copy-stability check below guards against -- once per pass, not per photo
        roots = local_roots(config)
        precache.check_layout()  # wipe a cache of an older layout, once
        try:
            drive = drive_source(config)
        except Exception as error:  # no key file: the Drive photos are skipped
            drive = None
            self.logger.warning(f"Google Drive source not available: {error}")
        magick = ImageMagick(config.get("convert_bin_path"))
        settings, fingerprint = precache.conversion(config, plugins)
        # a changed conversion invalidates the entries of the previous ones for
        # good (the engine picks only under the current fingerprint): remove
        # their folders before converting, so the quota accounts only for the
        # current entries (ADR 0016)
        removed = precache.remove_other_conversions(fingerprint)
        if removed:
            self.logger.info(f"Removed the cache folders of {removed} older conversion(s)")
        # the index stays open for the whole pass: every read is materialized up
        # front — no read cursor is ever held open (the engine's index is not in
        # WAL mode, an open reader would lock the service's writes out) — and
        # every status write is one short transaction
        with PhotoIndex(config.get("photo_db_file")) as index:
            # the deduplicated set -- the same one the slideshow picks from.
            # ``all_photos`` hands back a photo shared two ways twice, and the
            # watcher would then convert it (and cache it, and quota-account for
            # it) once per source
            photos = sorted(
                index.candidates(Selection()),
                key=lambda photo: photo.created,
                reverse=True,
            )  # the newest first: they are the ones to show soonest
            if not photos:
                return
            statuses = index.conversion_statuses()
            over_quota = self._over_quota()
            quota_logged = False
            converted = 0
            failed = 0
            transient = 0
            for photo in photos:
                if stop.is_set():
                    return
                # yield to the service while it changes the photo (keep switching fast)
                while host.busy and not stop.is_set():
                    if stop.wait(0.5):
                        return
                status = statuses.get((photo.source, photo.id))
                if status is not None and status.created != photo_time(photo):
                    status = None  # the file changed: the record does not apply anymore
                if status is not None and status.status == FAILED:
                    continue  # the watcher failed on it: it is not retried
                if not self._stable(photo, roots):
                    continue  # still being copied: convert it on a later pass
                try:
                    entry = precache.find(config, plugins, photo, fingerprint)
                except Exception as error:
                    self.logger.warning(
                        f"Could not check the cache of {photo.source} photo {photo.id}: {error}"
                    )
                    continue
                if entry is not None:
                    if (
                        status is None
                        or status.status != CONVERTED
                        or status.fingerprint != fingerprint
                    ):
                        # converted but not recorded (or recorded under another
                        # conversion): record it, so the engine can pick it
                        index.set_conversion(photo, CONVERTED, fingerprint=fingerprint)
                    continue
                if status is not None and status.status == CONVERTED:
                    # recorded as converted but the file is gone (evicted by the
                    # quota, removed by hand): not-yet-converted until it is
                    # converted again — the engine must not pick it in between
                    index.clear_conversion(photo.source, photo.id)
                if over_quota:
                    if not quota_logged:
                        quota_logged = True
                        self.logger.warning(
                            "The pre-convert cache is at its quota; photos stay"
                            " not-yet-converted until there is room"
                        )
                    continue
                try:
                    if self._convert(config, plugins, magick, drive, photo, settings, fingerprint):
                        converted += 1
                        index.set_conversion(photo, CONVERTED, fingerprint=fingerprint)
                        # a line per converted file: a pass over a backlog is
                        # otherwise silent until its summary at the end, which
                        # a full cache refill may not reach for an hour
                        self.logger.info(f"Pre-converted {photo.source} photo {photo.id}")
                except Exception as error:  # a broken photo, an unreachable share
                    if _transient(error):
                        # the machine was out of resources, not the photo: no
                        # record, a later pass retries it (the bench's OOM loop
                        # recorded 968 healthy photos as failed this way)
                        transient += 1
                        self.logger.debug(
                            f"Could not pre-convert {photo.source} photo {photo.id}: {error}"
                        )
                    else:
                        failed += 1
                        self.logger.warning(
                            f"Could not pre-convert {photo.source} photo {photo.id}: {error}"
                        )
                        index.set_conversion(
                            photo, FAILED, error=f"{type(error).__name__}: {error}"
                        )
                if _malloc_trim is not None:
                    # the conversions run in forked children (their memory dies
                    # with them); the parent still allocates a little per photo
                    # (index writes, the display's fallback conversion) -- hand
                    # the free heap back to the OS after every photo
                    _malloc_trim(0)
            index.prune_conversion()  # the photos gone from the index
            evicted = self._enforce_quota()
            if evicted:
                self._clear_evicted(index, config, fingerprint, photos, evicted)
        if converted or failed or transient:
            self.logger.info(
                f"Pre-converted {converted} photo(s), {failed} failed, {transient} deferred"
                f" (transient machine errors), of {len(photos)} indexed"
            )

    # a local file whose mtime is newer than this may still be being copied
    # (the family uploads the originals to the folder): converting a half-written
    # file caches a corrupt image -- ImageMagick tolerates a truncated JPEG and
    # fills the rest with gray, and the record would then say "converted"
    COPY_STABLE_SECONDS = 120.0

    @staticmethod
    def _stable(photo: Photo, roots: Mapping[str, str]) -> bool:
        """False while a file read in place may still be being copied; the photo
        is picked up on a later pass.

        "Read in place" is asked of :func:`root_of`, the same question
        :meth:`_original` answers: Google Drive is downloaded into the work
        directory and a plugin that fetches its own original is too, so neither
        can be half-copied here and both are always stable. An SMB share -- and
        any other folder of ``extra_local_paths`` -- *is* read in place (engine
        patch 0025), so its photos wait for the copy to settle like the primary
        folder's do: a half-written file on a NAS must not be cached as final.
        """
        if root_of(roots, photo.source) is None:
            return True
        try:
            mtime = os.stat(photo.id).st_mtime
        except OSError:
            return True  # gone or unreadable: the conversion reports it
        return time.time() - mtime >= Plugin.COPY_STABLE_SECONDS

    def _convert(
        self,
        config: ValueSource,
        plugins: PluginManager,
        magick: ImageMagick,
        drive: DriveSource | None,
        photo: Photo,
        settings: ConvertSettings,
        fingerprint: str,
    ) -> bool:
        """Get the original of ``photo`` and convert it into the cache; ``True``
        when a new entry was written. A downloaded original is removed after
        the conversion (a local file — the local folder, a mounted SMB share —
        is left alone)."""
        original = self._original(config, plugins, drive, photo)
        if original is None:
            return False
        work = precache.work_dir()
        downloaded = original.is_relative_to(work) if work.is_dir() else False
        try:
            return self._convert_in_child(
                config, plugins, magick, photo, original, settings, fingerprint
            )
        finally:
            if downloaded:
                original.unlink(missing_ok=True)

    def _convert_in_child(
        self,
        config: ValueSource,
        plugins: PluginManager,
        magick: ImageMagick,
        photo: Photo,
        original: Path,
        settings: ConvertSettings,
        fingerprint: str,
    ) -> bool:
        """Run ``precache.convert`` in a forked child and wait for it; ``True``
        when a new entry was written.

        The conversion decodes and re-encodes a panel-sized image -- the
        caption burn-in is Pillow, in this process: megabytes of buffers per
        photo. In the service process those buffers fragment the heap and
        glibc hands the space back only slowly; measured on the bench, RSS
        grew ~30 MB/min and the frame was headed for the OOM killer again even
        with a ``malloc_trim`` after every photo. A child that converts and
        exits gives every byte back to the OS at once and the service's heap
        stays flat.

        Forking is safe here: only the watcher thread survives the fork; the
        child never logs (the logging locks may be held by threads that no
        longer exist -- ``manager.disable`` turns every log call into a
        lock-free no-op); it never touches the index database (the parent
        records the result) nor the display; and copy-on-write protects the
        parent -- a child that corrupts its own copy of an allocator arena
        crashes the child, which the parent sees as a failure, not the
        service. A hung child is killed after ``CHILD_TIMEOUT``; a child that
        dies without reporting is a machine fault (transient, retried)."""
        read_fd, write_fd = os.pipe()
        try:
            pid = os.fork()
        except OSError:
            os.close(read_fd)
            os.close(write_fd)
            raise  # the machine could not create the child: transient (EAGAIN)
        if pid == 0:
            # the child: convert, report, exit -- never log, never touch the index
            os.close(read_fd)
            try:
                logging.Logger.manager.disable = logging.CRITICAL + 1
                written = precache.convert(
                    config, plugins, magick, photo, original, settings, fingerprint
                )
                os.write(write_fd, b"1" if written else b"0")
            except BaseException as error:  # the report must survive anything
                with contextlib.suppress(OSError):  # the pipe may already be gone
                    os.write(
                        write_fd,
                        f"{type(error).__name__}: {error}".encode("utf-8", "replace")[:3800],
                    )
            finally:
                os.close(write_fd)
                os._exit(0)
        os.close(write_fd)
        try:
            status = self._wait_child(pid)
            data = b""
            while chunk := os.read(read_fd, 4096):
                data += chunk
        finally:
            os.close(read_fd)
        if os.WIFSIGNALED(status):
            raise RuntimeError(f"the conversion child died with signal {os.WTERMSIG(status)}")
        if data == b"1":
            return True
        if data == b"0":
            return False
        raise RuntimeError(data.decode("utf-8", "replace") or "the conversion child left no report")

    @staticmethod
    def _wait_child(pid: int) -> int:
        """Wait for the child, killing it after ``CHILD_TIMEOUT`` so a hung
        conversion cannot keep the watcher thread forever."""
        deadline = time.monotonic() + CHILD_TIMEOUT
        while True:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done == pid:
                return status
            if time.monotonic() >= deadline:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                raise RuntimeError(
                    f"the conversion child exceeded {CHILD_TIMEOUT:.0f}s and was killed"
                )
            time.sleep(0.2)

    def _original(
        self,
        config: ValueSource,
        plugins: PluginManager,
        drive: DriveSource | None,
        photo: Photo,
    ) -> Path | None:
        """The file of ``photo``: the local file for local photos (an SMB share
        arrives as a mounted local folder), a download for Google Drive, the
        plugin's own fetch for plugin sources; ``None`` when it cannot be got."""
        if photo.source == DRIVE_SOURCE:
            if drive is None:
                return None  # logged once per pass when the pass started
            work = precache.work_dir()
            work.mkdir(parents=True, exist_ok=True)
            return drive.download(photo, str(work), _work_name(photo)).path
        plugin = plugins.source_of(photo)
        if plugin is not None and plugin.implements("fetch_photo"):
            work = precache.work_dir()
            work.mkdir(parents=True, exist_ok=True)
            return plugin.fetch_photo(photo, work, _work_name(photo))
        local = Path(photo.id)  # local photos (also of plugins without fetch_photo)
        return local if local.is_file() else None

    def _over_quota(self) -> bool:
        """Whether the cache already holds at least ``quota_mb``: converting
        more would only evict, so a pass converts nothing and the photos stay
        not-yet-converted (until the quota is raised or the library shrinks)."""
        quota_mb = self.config.getint("quota_mb")
        if quota_mb <= 0:
            return False  # no limit
        return sum(size for _, _, size in self._cache_folders()) >= quota_mb * 1024 * 1024

    def _cache_folders(self) -> list[tuple[float, Path, int]]:
        """(when converted, the folder, its size) of every cache entry."""
        cache = precache.cache_dir()
        if not cache.is_dir():
            return []
        folders = []
        for final in cache.glob("*/*/*/final.jpg"):
            folder = final.parent
            try:
                size = sum(f.stat().st_size for f in folder.iterdir() if f.is_file())
                mtime = final.stat().st_mtime
            except OSError:
                continue  # changing under us (a conversion, an eviction)
            folders.append((mtime, folder, size))
        return folders

    def _enforce_quota(self) -> set[Path]:
        """Keep the cache under ``quota_mb``: evict the oldest photo folders.
        Returns the evicted folders, so their photos can be recorded as
        not-yet-converted again (their converted file is gone)."""
        quota_mb = self.config.getint("quota_mb")
        if quota_mb <= 0:
            return set()  # no limit
        folders = self._cache_folders()
        total = sum(size for _, _, size in folders)
        limit = quota_mb * 1024 * 1024
        evicted: set[Path] = set()
        for _, folder, size in sorted(folders):  # the oldest converted first
            if total <= limit:
                break
            shutil.rmtree(folder, ignore_errors=True)
            total -= size
            evicted.add(folder)
            self.logger.info(f"Pre-convert cache over its quota: evicted {folder.name}")
        return evicted

    def _clear_evicted(
        self,
        index: PhotoIndex,
        config: ValueSource,
        fingerprint: str,
        photos: list[Photo],
        evicted: set[Path],
    ) -> None:
        """Forget the converted records of the evicted photos under this
        conversion, so the engine stops offering them: a photo change must not
        skip a photo whose converted file is not there."""
        folders = {
            precache.entry(config, fingerprint, photo).final.parent: photo for photo in photos
        }
        for folder in evicted:
            photo = folders.get(folder)
            if photo is not None:
                index.clear_conversion(photo.source, photo.id)
