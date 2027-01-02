"""Adding and removing sources from the phone, with the helper and the engine
faked (no frame, no root, no mount needed).

The two halves under test are the ones that touch the outside world: the
``phrame-smb`` root helper (run through a recorded runner, password on stdin) and
the engine's settings (read and written through a fake ``SourceSettings``). What
is pinned here is the behaviour the frame depends on and cannot be checked on the
host otherwise:

* a share is installed by the helper and then appended to the engine's
  ``extra_local_paths`` -- and the password travels on stdin, never in an argv;
* a settings write that fails after the install **rolls the share back**, and a
  rollback that fails too says so out loud;
* a removal whose settings write fails is only a warning -- the share is gone;
* the Drive folder list is written with the switch that uses it, and removing the
  last folder switches Drive off in the same change (the engine refuses an empty
  folder list on its own);
* a folder that would corrupt the list (a comma, a line break, nothing at all) is
  refused before anything runs;
* a removal also forgets the source in the engine's photo index -- the tab
  lists every indexed source, so a removed share whose indexed rows were kept
  would stay on screen forever -- and nothing is ever written to an index that
  does not exist;
* a removal also takes the source's converted photos away: its folder in the
  pre-convert cache (beside the index) and its ``conversion_status`` records
  go with it, so a removed share stops eating the SD card (the 2027-01-02
  Mamka case) -- and a source name that is not one path component never
  touches the cache;
* an unreachable engine leaves the Sources tab usable, not broken.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from webui.phrame_webui.shares import ShareError, Shares


class FakeSettings:
    """A ``SourceSettings``: serves canned values and records every write.

    ``fail_writes`` makes ``set_settings`` raise, which is how the rollback paths
    are reached; the read still works, because the code reads the current list
    before it writes to it.
    """

    def __init__(self, values: dict[str, str] | None = None, *, fail_writes: bool = False) -> None:
        self.values = dict(values or {})
        self.writes: list[dict[str, Any]] = []
        self.fail_writes = fail_writes

    def setting(self, name: str) -> str:
        return self.values.get(name, "")

    def set_settings(self, values: dict[str, Any]) -> None:
        if self.fail_writes:
            raise RuntimeError("the engine did not accept the settings change")
        self.writes.append(dict(values))
        self.values.update({key: str(value) for key, value in values.items()})


class DownSettings(FakeSettings):
    """An engine that is restarting: every read fails, as ``EngineClient`` does."""

    def setting(self, name: str) -> str:
        raise RuntimeError("the engine did not report its settings")


class FakeHelper:
    """Stands in for ``phrame-smb``: records every call, answers from a queue.

    An answer is a dict (the helper's JSON, exit 0), a
    ``subprocess.CompletedProcess`` (returned untouched) or an exception to
    raise. ``ran`` asks whether any recorded argv starts with the given words --
    compared as a list, because ``*words`` is a tuple and never equals an argv.
    """

    def __init__(self, *answers: object) -> None:
        self.calls: list[tuple[list[str], str]] = []
        self._answers = list(answers)

    def __call__(self, argv: list[str], password: str) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), password))
        answer = self._answers.pop(0) if self._answers else {"ok": True}
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, subprocess.CompletedProcess):
            return answer
        return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")

    def ran(self, *words: str) -> bool:
        return any(list(words) == argv[: len(words)] for argv, _ in self.calls)


def refusing(error: str) -> subprocess.CompletedProcess[str]:
    """A refusal the way the helper reports one: JSON on stdout, a non-zero exit."""
    return subprocess.CompletedProcess([], 1, json.dumps({"ok": False, "error": error}), "")


SHARE = {"name": "f", "host": "h", "share": "s", "user": "u", "domain": ""}
INSTALLED = {"ok": True, "name": "f", "label": "f", "mount_point": "/mnt/phrame/f"}


#: A unit directory that never holds anything, so no entry reads as a share by
#: default; the tests that care pass a real (tmp) directory with unit files in it.
NO_UNITS = Path("/nonexistent-phrame-units")

#: Likewise an index that does not exist, so removals never touch a real one;
#: the tests that care pass a seeded one (``seeded_index``).
NO_INDEX = Path("/nonexistent-phrame-index")


def manager(
    settings: FakeSettings,
    helper: FakeHelper,
    *,
    unit_dir: Path = NO_UNITS,
    index: Path = NO_INDEX,
    cache: Path | None = None,
) -> Shares:
    """A ``Shares`` wired to the fakes, with a fixed uid/gid for determinism.

    ``cache`` pins the pre-convert cache folder; left at ``None`` the manager
    derives it from the index (``<index dir>/preconvert``, the frame's own
    shape), which is what the cache tests exercise.
    """
    return Shares(
        settings,
        helper="/usr/local/bin/phrame-smb",
        runner=helper,
        uid=1000,
        gid=1000,
        unit_dir=unit_dir,
        index=index,
        cache=cache,
    )


def seeded_index(tmp_path: Path, *sources: str) -> Path:
    """A real photo-index file with one row per source in every table the
    removal prunes (the engine's own ``keep_sources`` list)."""
    path = tmp_path / "photos.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(
            "CREATE TABLE photos (source TEXT, id TEXT);"
            "CREATE TABLE source_state (source TEXT, key TEXT, value TEXT);"
            "CREATE TABLE listing (source TEXT, file TEXT);"
        )
        for source in sources:
            connection.execute("INSERT INTO photos VALUES (?, ?)", (source, "a.jpg"))
            connection.execute("INSERT INTO source_state VALUES (?, ?, ?)", (source, "k", "v"))
            connection.execute("INSERT INTO listing VALUES (?, ?)", (source, "a.jpg"))
        connection.commit()
    return path


def indexed_sources(path: Path) -> set[str]:
    """The sources the index still holds rows for (all three tables at once)."""
    with closing(sqlite3.connect(path)) as connection:
        found: set[str] = set()
        for table in ("photos", "source_state", "listing"):
            found.update(row[0] for row in connection.execute(f"SELECT source FROM {table}"))
        return found


# -- adding an SMB share ----------------------------------------------------


def test_adding_a_share_appends_its_entry_to_the_engine():
    settings = FakeSettings({"extra_local_paths": ""})
    manager(settings, FakeHelper(INSTALLED)).add_share(SHARE, "pw")
    assert settings.writes == [{"extra_local_paths": "/mnt/phrame/f=f"}]


def test_adding_a_share_keeps_the_entries_already_there():
    """The list is ``STRING_LIST`` text: appending one entry must not drop the
    others, or a second share would remove the first one's source."""
    settings = FakeSettings({"extra_local_paths": "/mnt/attic=attic"})
    manager(settings, FakeHelper(INSTALLED)).add_share(SHARE, "pw")
    assert settings.writes == [{"extra_local_paths": "/mnt/attic=attic,/mnt/phrame/f=f"}]


def test_the_password_goes_on_stdin_and_never_on_the_command_line():
    settings = FakeSettings({"extra_local_paths": ""})
    helper = FakeHelper(INSTALLED)
    manager(settings, helper).add_share(SHARE, "s3cret")
    argv, password = helper.calls[0]
    assert argv[:4] == ["sudo", "-n", "/usr/local/bin/phrame-smb", "add"]
    # the mount point defaults to the frame's own directory plus the name
    assert argv[argv.index("--mount-point") + 1] == "/mnt/phrame/f"
    # the mounted files belong to the user that draws them
    assert argv[argv.index("--uid") + 1] == "1000"
    assert argv[argv.index("--gid") + 1] == "1000"
    # an argument is readable in the process list by every user of the frame
    assert not any("s3cret" in word for word in argv)
    assert password == "s3cret\n"


def test_a_mount_point_outside_the_frames_directory_is_refused():
    """The web UI has no login, and the mount point reaches a root-run helper that
    writes a unit for it: without this, anyone on the LAN could mount a share of
    their own over ``/etc`` and shadow the frame's configuration."""
    settings = FakeSettings({"extra_local_paths": ""})
    helper = FakeHelper(INSTALLED)
    for point in ("/etc", "/var/lib/phrame", "/mnt/phrame-elsewhere/f", "../etc"):
        with pytest.raises(ShareError) as failure:
            manager(settings, helper).add_share({**SHARE, "mount_point": point}, "pw")
        assert "/mnt/phrame" in str(failure.value)
    # nothing ran as root, and the engine's configuration is untouched
    assert helper.calls == []
    assert settings.writes == []


def test_a_mount_point_inside_the_frames_directory_is_honoured():
    """The form offers the field, so a sub-directory of the frame's own mount
    directory is a legitimate choice and must reach the helper."""
    settings = FakeSettings({"extra_local_paths": ""})
    helper = FakeHelper({**INSTALLED, "mount_point": "/mnt/phrame/family/nas"})
    manager(settings, helper).add_share({**SHARE, "mount_point": "/mnt/phrame/family/nas"}, "pw")
    assert helper.calls[0][0][helper.calls[0][0].index("--mount-point") + 1] == (
        "/mnt/phrame/family/nas"
    )


# -- the settings write that fails after the install ------------------------


def test_a_settings_write_that_fails_rolls_the_share_back():
    """A mount point the engine does not know is a share the owner can see
    nowhere -- no button in the tab to remove it -- so the install is taken
    back rather than left half done."""
    settings = FakeSettings({"extra_local_paths": ""}, fail_writes=True)
    helper = FakeHelper(INSTALLED)
    with pytest.raises(ShareError) as failure:
        manager(settings, helper).add_share(SHARE, "pw")
    assert "did not take it as a source" in str(failure.value)
    # the rollback ran: a second helper call, removing what the first installed
    assert len(helper.calls) == 2
    assert helper.calls[1][0][:4] == ["sudo", "-n", "/usr/local/bin/phrame-smb", "remove"]
    assert helper.calls[1][0][4] == "/mnt/phrame/f"


def test_a_rollback_that_also_fails_says_so():
    settings = FakeSettings({"extra_local_paths": ""}, fail_writes=True)
    helper = FakeHelper(INSTALLED, refusing("the share is busy"))
    with pytest.raises(ShareError) as failure:
        manager(settings, helper).add_share(SHARE, "pw")
    message = str(failure.value)
    assert "did not take it as a source" in message
    assert "taking it back failed too" in message
    assert "the share is busy" in message


# -- removing an SMB share --------------------------------------------------


def test_removing_a_share_takes_it_out_of_the_list():
    settings = FakeSettings({"extra_local_paths": "/mnt/phrame/f=f,/mnt/attic=attic"})
    helper = FakeHelper({"ok": True, "mount_point": "/mnt/phrame/f", "removed": ["unit"]})
    result = manager(settings, helper).remove_share("/mnt/phrame/f")
    assert result["ok"] is True
    assert settings.writes == [{"extra_local_paths": "/mnt/attic=attic"}]
    assert helper.ran("sudo", "-n", "/usr/local/bin/phrame-smb", "remove", "/mnt/phrame/f")


def test_removing_a_share_the_engine_still_lists_is_a_warning():
    """The share is gone either way; mounting it back to keep the list tidy
    would undo the removal the owner asked for."""
    settings = FakeSettings({"extra_local_paths": "/mnt/phrame/f=f"}, fail_writes=True)
    helper = FakeHelper({"ok": True, "mount_point": "/mnt/phrame/f", "removed": ["unit"]})
    result = manager(settings, helper).remove_share("/mnt/phrame/f")
    assert result["ok"] is True
    assert "warning" in result
    assert "engine still lists it" in result["warning"]


def test_removing_something_that_is_not_a_mount_point_is_refused():
    settings = FakeSettings({"extra_local_paths": ""})
    helper = FakeHelper()
    with pytest.raises(ShareError):
        manager(settings, helper).remove_share("not-a-path")
    assert helper.calls == []


# -- adding a plain local folder ------------------------------------------------


def test_adding_a_local_folder_appends_its_path_to_the_engine():
    """Nothing is installed for a folder that already lives on the frame -- it is
    one entry of ``extra_local_paths``, and the engine indexes it on its next
    sync like any other folder."""
    settings = FakeSettings({"extra_local_paths": ""})
    helper = FakeHelper()
    manager(settings, helper).add_local_folder("/srv/photos")
    assert settings.writes == [{"extra_local_paths": "/srv/photos"}]
    assert helper.calls == []  # and no root helper runs for it


def test_a_local_folder_can_carry_a_name():
    settings = FakeSettings({"extra_local_paths": ""})
    manager(settings, FakeHelper()).add_local_folder("/srv/photos", "Fotky")
    assert settings.writes == [{"extra_local_paths": "/srv/photos=Fotky"}]


def test_the_engine_is_not_touched_when_the_folder_is_already_listed():
    """The same folder twice is one source: the engine skips a duplicate entry
    anyway, but writing it again would restart its full scan for nothing."""
    settings = FakeSettings({"extra_local_paths": "/srv/photos"})
    answer = manager(settings, FakeHelper()).add_local_folder("/srv/photos/")
    assert settings.writes == []
    assert answer["unchanged"] is True


@pytest.mark.parametrize(
    "path", ["", "   ", "relative/path", "/srv/photos,x", "/srv/pho=tos", "/srv/x\ny"]
)
def test_a_path_that_would_break_the_list_is_refused(path):
    """A comma is the list's delimiter, a line break ends the entry in the
    configuration file and an ``=`` would silently split it into a path and a
    label the owner never gave."""
    settings = FakeSettings({"extra_local_paths": ""})
    with pytest.raises(ShareError):
        manager(settings, FakeHelper()).add_local_folder(path)
    assert settings.writes == []


@pytest.mark.parametrize("name", ["Local", "Drive"])
def test_a_name_the_engine_reserves_is_refused(name):
    """Two sources of one name share their scan state and remove each other's
    photos, so the engine's own names are off limits for a label."""
    settings = FakeSettings({"extra_local_paths": ""})
    with pytest.raises(ShareError):
        manager(settings, FakeHelper()).add_local_folder("/srv/photos", name)
    assert settings.writes == []


def test_removing_a_local_folder_takes_it_out_of_the_engine():
    settings = FakeSettings({"extra_local_paths": "/srv/a,/srv/b=b"})
    answer = manager(settings, FakeHelper()).remove_local_folder("/srv/a")
    assert settings.writes == [{"extra_local_paths": "/srv/b=b"}]
    assert answer["ok"] is True


def test_removing_the_last_local_folder_leaves_an_empty_list():
    """Unlike ``drive_folders`` (a required entry the engine refuses empty),
    ``extra_local_paths`` is optional, so an emptied list is a valid write and
    needs no companion switch."""
    settings = FakeSettings({"extra_local_paths": "/srv/a"})
    manager(settings, FakeHelper()).remove_local_folder("/srv/a")
    assert settings.writes == [{"extra_local_paths": ""}]


def test_removing_an_unlisted_folder_changes_nothing():
    settings = FakeSettings({"extra_local_paths": "/srv/a"})
    answer = manager(settings, FakeHelper()).remove_local_folder("/srv/zzz")
    assert settings.writes == []
    assert answer["unchanged"] is True


# -- a removal also forgets the source in the photo index ---------------------


def test_removing_a_share_forgets_it_in_the_photo_index(tmp_path) -> None:
    """The Sources tab lists every source the index holds, not only the
    configured ones: without pruning the index, a removed share would stay on
    screen forever -- unmounted, with a stale count and no way to remove it
    again. The engine keeps the rows until someone asks it to forget them."""
    index = seeded_index(tmp_path, "f", "g")
    settings = FakeSettings({"extra_local_paths": "/mnt/attic=attic,/mnt/phrame/f=f"})
    manager(settings, FakeHelper(), index=index).remove_share("/mnt/phrame/f")
    assert indexed_sources(index) == {"g"}
    # the configuration entry is gone too -- both halves of the removal
    assert settings.writes == [{"extra_local_paths": "/mnt/attic=attic"}]


def test_removing_a_local_folder_forgets_it_under_its_label(tmp_path) -> None:
    index = seeded_index(tmp_path, "pics", "other")
    settings = FakeSettings({"extra_local_paths": "/srv/pics=pics"})
    manager(settings, FakeHelper(), index=index).remove_local_folder("/srv/pics")
    assert indexed_sources(index) == {"other"}


def test_an_unlabelled_folder_is_forgotten_under_its_own_name(tmp_path) -> None:
    """Without a label the engine indexes the folder under its own name, so
    that is the name the removal has to forget."""
    index = seeded_index(tmp_path, "pics")
    settings = FakeSettings({"extra_local_paths": "/srv/pics"})
    manager(settings, FakeHelper(), index=index).remove_local_folder("/srv/pics")
    assert indexed_sources(index) == set()


def test_a_removal_whose_settings_write_fails_leaves_the_index_alone(tmp_path) -> None:
    """The entry stays in the configuration (the write failed, the share is
    only a warning), so the source is still configured and must stay indexed."""
    index = seeded_index(tmp_path, "f")
    settings = FakeSettings({"extra_local_paths": "/mnt/phrame/f=f"}, fail_writes=True)
    answer = manager(settings, FakeHelper(), index=index).remove_share("/mnt/phrame/f")
    assert "warning" in answer
    assert indexed_sources(index) == {"f"}


def test_an_unlisted_removal_changes_nothing_in_the_index(tmp_path) -> None:
    """Nothing left the list, so no name can be derived from an entry -- the
    index is left exactly as it was rather than guessed at."""
    index = seeded_index(tmp_path, "f")
    settings = FakeSettings({"extra_local_paths": ""})
    manager(settings, FakeHelper(), index=index).remove_share("/mnt/phrame/f")
    assert indexed_sources(index) == {"f"}


def test_a_missing_index_is_not_created(tmp_path) -> None:
    """A frame whose engine never wrote an index (or a test): the removal must
    not fabricate an empty database file at the index path."""
    index = tmp_path / "photos.db"
    settings = FakeSettings({"extra_local_paths": "/mnt/phrame/f=f"})
    manager(settings, FakeHelper(), index=index).remove_share("/mnt/phrame/f")
    assert not index.exists()


# -- a removal also takes the source's converted photos away -------------------


def seeded_cache(tmp_path: Path, *sources: str) -> Path:
    """A pre-convert cache in the engine's own shape: one folder per source
    (``<cache>/<source>/<fingerprint>/<hash>/final.jpg``, patch 0005), beside
    the index file ``seeded_index`` writes."""
    root = tmp_path / "preconvert"
    for source in sources:
        folder = root / source / "fingerprint0" / "abcd1234"
        folder.mkdir(parents=True)
        (folder / "final.jpg").write_bytes(b"jpeg")
    return root


def test_removing_a_share_removes_its_converted_photos(tmp_path) -> None:
    """The 2027-01-02 case: the Mamka share was removed but its pre-convert
    cache folder (11 MB on the frame) went on eating the SD card. The cache
    sits beside the index and its per-source folder *is* the source's
    converted photos, so the removal takes it away -- and only it: the other
    sources' entries stay."""
    index = seeded_index(tmp_path, "f", "g")
    cache = seeded_cache(tmp_path, "f", "g")
    settings = FakeSettings({"extra_local_paths": "/mnt/phrame/f=f,/mnt/phrame/g=g"})
    manager(settings, FakeHelper(), index=index).remove_share("/mnt/phrame/f")
    assert not (cache / "f").exists()
    assert (cache / "g" / "fingerprint0" / "abcd1234" / "final.jpg").is_file()


def test_removing_a_local_folder_removes_its_converted_photos(tmp_path) -> None:
    """Same for a plain local folder: the source's folder in the cache goes
    with its configuration entry."""
    index = seeded_index(tmp_path, "pics")
    cache = seeded_cache(tmp_path, "pics", "other")
    settings = FakeSettings({"extra_local_paths": "/srv/pics=pics"})
    manager(settings, FakeHelper(), index=index).remove_local_folder("/srv/pics")
    assert not (cache / "pics").exists()
    assert (cache / "other" / "fingerprint0" / "abcd1234" / "final.jpg").is_file()


def test_the_conversion_records_of_a_removed_source_go_too(tmp_path) -> None:
    """The watcher's ``conversion_status`` rows describe photos of a source
    that no longer exists; they are deleted in the same write as the index
    rows, so a source added again starts from a clean record."""
    index = tmp_path / "photos.db"
    with closing(sqlite3.connect(index)) as connection:
        connection.executescript(
            "CREATE TABLE photos (source TEXT, id TEXT);"
            "CREATE TABLE source_state (source TEXT, key TEXT, value TEXT);"
            "CREATE TABLE listing (source TEXT, file TEXT);"
            "CREATE TABLE conversion_status (source TEXT, id TEXT, status TEXT);"
        )
        connection.execute("INSERT INTO photos VALUES ('f', 'a.jpg')")
        connection.execute("INSERT INTO conversion_status VALUES ('f', 'a.jpg', 'converted')")
        connection.execute("INSERT INTO conversion_status VALUES ('g', 'b.jpg', 'converted')")
        connection.commit()
    settings = FakeSettings({"extra_local_paths": "/mnt/phrame/f=f"})
    manager(settings, FakeHelper(), index=index).remove_share("/mnt/phrame/f")
    with closing(sqlite3.connect(index)) as connection:
        rows = connection.execute("SELECT source FROM conversion_status").fetchall()
    assert rows == [("g",)]


def test_a_source_name_that_is_not_a_path_component_never_touches_the_cache(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A label reaches the cache path resolution verbatim, and a hand-written
    configuration could carry one that is not a single path component (``..``
    walks out of the cache). The removal must refuse such a name instead of
    deleting whatever it resolves to -- here, the frame's own data folder."""
    index = tmp_path / "photos.db"
    (tmp_path / "precious.txt").write_text("the engine's data dir, more or less")
    monkeypatch.setenv("PHRAME_PRECONVERT_DIR", str(tmp_path / "preconvert"))
    settings = FakeSettings({"extra_local_paths": "/srv/pics=.."})
    manager(settings, FakeHelper(), index=index).remove_local_folder("/srv/pics")
    assert (tmp_path / "precious.txt").exists()
    # the configuration entry is gone like any other removal -- only the cache
    # walk-out is refused
    assert settings.values["extra_local_paths"] == ""


def test_the_cache_folder_is_read_from_the_environment_for_tests(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``PHRAME_PRECONVERT_DIR`` is the seam the frame's own deployment and
    tests both use to say where the cache lives, the way ``PHRAME_PHOTO_INDEX``
    says where the index is."""
    index = seeded_index(tmp_path, "f")
    elsewhere = tmp_path / "somewhere" / "cache"
    elsewhere.mkdir(parents=True)
    (elsewhere / "f" / "x").mkdir(parents=True)
    monkeypatch.setenv("PHRAME_PRECONVERT_DIR", str(elsewhere))
    settings = FakeSettings({"extra_local_paths": "/mnt/phrame/f=f"})
    manager(settings, FakeHelper(), index=index).remove_share("/mnt/phrame/f")
    assert not (elsewhere / "f").exists()


# -- what the Sources tab shows -----------------------------------------------


def test_the_overview_reports_the_configured_shares_and_which_are_mounted(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A NAS that is down is exactly what the owner wants to see, so ``mounted``
    is asked of the filesystem on every load rather than remembered. An entry
    written by hand carries no label, and the folder's own name is the guess.
    Both entries carry the helper's ``.mount`` unit, so both read as shares, and
    each reports the remote share its unit mounts -- what the tab shows instead
    of the local mount point."""
    (tmp_path / "mnt-phrame-family.mount").write_text(
        "[Mount]\nWhat=//nas.local/zalohy/Fotky\nWhere=/mnt/phrame/family\n"
    )
    (tmp_path / "mnt-attic.mount").write_text("[Mount]\nWhat=//nas.local/attic\n")
    monkeypatch.setattr(os.path, "ismount", lambda path: path == "/mnt/phrame/family")
    settings = FakeSettings({"extra_local_paths": "/mnt/phrame/family=family,/mnt/attic"})
    helper = FakeHelper()
    assert manager(settings, helper, unit_dir=tmp_path).overview() == {
        "shares": [
            {
                "name": "family",
                "mount_point": "/mnt/phrame/family",
                "mounted": True,
                "remote": "//nas.local/zalohy/Fotky",
            },
            {
                "name": "attic",
                "mount_point": "/mnt/attic",
                "mounted": False,
                "remote": "//nas.local/attic",
            },
        ],
        "local_folders": [],
        "drive": False,
        "drive_folders": [],
        "drive_account": None,
    }
    assert helper.calls == []  # and reading the tab runs nothing as root


def test_a_share_unit_without_a_what_line_has_no_remote_to_show(tmp_path) -> None:
    """The remote share is read from the unit's ``What=`` line; a unit that
    somehow lacks it reports no remote rather than failing the whole tab (the
    page then falls back to the mount point)."""
    (tmp_path / "mnt-phrame-family.mount").write_text("[Mount]\nWhere=/mnt/phrame/family\n")
    settings = FakeSettings({"extra_local_paths": "/mnt/phrame/family=family"})
    shares = manager(settings, FakeHelper(), unit_dir=tmp_path).overview()["shares"]
    assert shares == [
        {"name": "family", "mount_point": "/mnt/phrame/family", "mounted": False, "remote": ""}
    ]


def test_the_overview_splits_shares_from_plain_local_folders(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list holds both kinds and the frame tells them apart: the share's
    installation left a ``.mount`` unit behind (only the helper writes those), a
    plain folder has none. A folder on a disk that is not plugged in is not an
    error -- it reads as missing, and the tab says so."""
    (tmp_path / "mnt-phrame-family.mount").write_text("[Mount]\nWhat=//nas.local/family\n")
    monkeypatch.setattr(os.path, "ismount", lambda path: False)
    monkeypatch.setattr(os.path, "isdir", lambda path: path == str(tmp_path / "usb" / "photos"))
    usb_photos = tmp_path / "usb" / "photos"
    settings = FakeSettings(
        {"extra_local_paths": f"/mnt/phrame/family=family,{usb_photos},/mnt/attic"}
    )
    assert manager(settings, FakeHelper(), unit_dir=tmp_path).overview() == {
        "shares": [
            {
                "name": "family",
                "mount_point": "/mnt/phrame/family",
                "mounted": False,
                "remote": "//nas.local/family",
            }
        ],
        "local_folders": [
            {"name": "photos", "path": str(usb_photos), "exists": True},
            # an entry written by hand carries no label; the folder's own name
            # is the guess, the same derivation the engine makes
            {"name": "attic", "path": "/mnt/attic", "exists": False},
        ],
        "drive": False,
        "drive_folders": [],
        "drive_account": None,
    }


def test_the_overview_reports_the_drive_folders_and_the_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(os.path, "ismount", lambda path: False)
    settings = FakeSettings({"drive_folders": "1AbC,1DeF", "use_drive": "1"})
    assert manager(settings, FakeHelper()).overview() == {
        "shares": [],
        "local_folders": [],
        "drive": True,
        "drive_folders": ["1AbC", "1DeF"],
        "drive_account": None,
    }


def test_the_overview_reports_the_address_folders_have_to_be_shared_with(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The add-folder form's docs snippet names the frame's service account:
    the ``client_email`` of the key file the engine points at. The identity is
    not the secret -- the key inside the same file never leaves it."""
    key = tmp_path / "drive_key.json"
    key.write_text(json.dumps({"client_email": "phrame@project.iam.gserviceaccount.com"}))
    monkeypatch.setattr(os.path, "ismount", lambda path: False)
    settings = FakeSettings({"drive_folders": "1AbC", "use_drive": "1", "drive_key_file": str(key)})
    assert manager(settings, FakeHelper()).overview()["drive_account"] == (
        "phrame@project.iam.gserviceaccount.com"
    )


def test_a_frame_without_a_readable_key_has_no_address_to_show(tmp_path) -> None:
    """Drive off, or a key the web UI's user cannot read: the tab says so
    instead of guessing an address."""
    from webui.phrame_webui.shares import drive_account_email

    settings = FakeSettings({"drive_key_file": str(tmp_path / "missing.json")})
    assert drive_account_email(settings) is None
    # a key file that holds no email either
    empty = tmp_path / "empty.json"
    empty.write_text("{}")
    assert drive_account_email(FakeSettings({"drive_key_file": str(empty)})) is None


def test_a_restarting_engine_leaves_the_tab_usable() -> None:
    """The events come from the photo index and the folders from the engine, so
    one being unreachable must not blank the other half of the tab."""
    reported = manager(DownSettings(), FakeHelper()).overview()
    assert reported["error"]
    assert reported["shares"] == []
    assert reported["local_folders"] == []
    assert reported["drive_folders"] == []
    assert reported["drive"] is False


# -- the Drive folders as the tab shows them (link, name, owner) --------------


def test_a_folder_id_is_read_from_an_id_or_a_link() -> None:
    from webui.phrame_webui.shares import drive_folder_id

    assert drive_folder_id("1AbCdEf_123456789") == "1AbCdEf_123456789"
    assert (
        drive_folder_id("https://drive.google.com/drive/folders/1AbCdEf_123456789")
        == "1AbCdEf_123456789"
    )
    assert (
        drive_folder_id("https://drive.google.com/drive/u/0/folders/1AbCdEf_123456789#x")
        == "1AbCdEf_123456789"
    )
    assert (
        drive_folder_id("https://drive.google.com/open?id=1AbCdEf_123456789&authuser=0")
        == "1AbCdEf_123456789"
    )
    # not an id and not a folder link: nothing to look up
    assert drive_folder_id("") == ""
    assert drive_folder_id("short") == ""


def test_a_folder_link_is_the_recorded_one_or_built_from_the_id() -> None:
    from webui.phrame_webui.shares import drive_folder_link

    recorded = "https://drive.google.com/drive/folders/1AbCdEf_123456789?usp=drivesdk"
    assert drive_folder_link("1AbCdEf_123456789", {"link": recorded}) == recorded
    # a folder the scan has not described yet still gets a working link
    assert (
        drive_folder_link("1AbCdEf_123456789", None)
        == "https://drive.google.com/drive/folders/1AbCdEf_123456789"
    )
    # a value that is neither a link nor a readable id gives nothing
    assert drive_folder_link("not a folder", None) == ""


def test_the_configured_folders_carry_their_link_name_and_owner() -> None:
    from webui.phrame_webui.shares import drive_folder_rows

    meta = {
        "1AbCdEf_123456789": {
            "name": "Cesta",
            "owner_name": "Alena",
            "owner_email": "alena@example.com",
            "link": "https://drive.google.com/drive/folders/1AbCdEf_123456789",
        }
    }
    rows = drive_folder_rows(["1AbCdEf_123456789", "unscanned-folder-id"], meta)
    assert rows[0] == {
        "folder": "1AbCdEf_123456789",
        "link": "https://drive.google.com/drive/folders/1AbCdEf_123456789",
        "name": "Cesta",
        "owner_name": "Alena",
        "owner_email": "alena@example.com",
    }
    # an unscanned folder keeps its raw value (for the remove request) and a
    # link built from its id, but no name or owner
    assert rows[1]["folder"] == "unscanned-folder-id"
    assert rows[1]["link"] == "https://drive.google.com/drive/folders/unscanned-folder-id"
    assert rows[1]["name"] == ""
    assert rows[1]["owner_name"] == ""


# -- adding a folder: a pasted link is stored as the folder id ----------------


def test_a_pasted_link_is_stored_as_the_folder_id() -> None:
    """The 2027-01-02 case: the owner pasted a full Drive link -- with its
    ``/u/N/`` prefix and its ``?resourcekey=`` tail -- and the configuration
    must hold the bare folder id, not the URL: the prefix and the tail belong
    to how the folder was reached, not to the folder itself."""
    folder_id = "0Bxp2EdN7Gf1BfnkwV2pNeTk0R2lUMHhiX1BKQURpajBvLXp6MjBHc2k3NTZ3ZzNaSzUxMFE"
    link = f"https://drive.google.com/drive/u/3/folders/{folder_id}?resourcekey=0-0QiIbKUoDX"
    settings = FakeSettings({"drive_folders": "", "use_drive": "0"})
    result = manager(settings, FakeHelper()).add_drive_folder(link)
    assert result["ok"] is True
    assert result["folder"] == folder_id
    assert settings.values["drive_folders"] == folder_id
    assert settings.values["use_drive"] == "1"


def test_the_same_folder_as_id_and_link_is_one_entry() -> None:
    """Duplicate detection sees through the shape: a folder configured as a
    link and then added as its id -- or the other way round -- is one entry,
    not two. The engine would list it once (it normalises too), but the
    Sources tab would show two rows."""
    folder_id = "1AbCdEf_123456789"
    link = f"https://drive.google.com/drive/folders/{folder_id}"
    settings = FakeSettings({"drive_folders": link, "use_drive": "1"})
    assert manager(settings, FakeHelper()).add_drive_folder(folder_id)["unchanged"] is True
    assert settings.writes == []
    settings = FakeSettings({"drive_folders": folder_id, "use_drive": "1"})
    assert manager(settings, FakeHelper()).add_drive_folder(link)["unchanged"] is True
    assert settings.writes == []


def test_a_value_that_is_neither_id_nor_link_is_refused_at_once() -> None:
    """The shape is settled locally, with the same patterns the engine's
    ``folder_id`` uses, instead of travelling to the engine and coming back
    as a 400 -- and nothing is written for a value the tab already knows is
    not a folder."""
    settings = FakeSettings({"drive_folders": "", "use_drive": "0"})
    with pytest.raises(ShareError, match="folder id or link"):
        manager(settings, FakeHelper()).add_drive_folder("https://example.com/photos")
    assert settings.writes == []


def test_a_removal_still_matches_the_configured_entry_verbatim() -> None:
    """Normalisation is an add-time concern: a removal sends back the very
    entry the tab shows -- which on a config written before the normalisation
    may still be a link -- and the engine matches that entry as it stands."""
    folder_id = "1AbCdEf_123456789"
    link = f"https://drive.google.com/drive/folders/{folder_id}"
    settings = FakeSettings({"drive_folders": link, "use_drive": "1"})
    result = manager(settings, FakeHelper()).remove_drive_folder(link)
    assert result["folder"] == link
    assert settings.values["drive_folders"] == ""
    assert settings.values["use_drive"] == "0"
