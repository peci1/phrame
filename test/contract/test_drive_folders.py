"""The engine's rule about an empty ``drive_folders``, which the phone depends on.

``webui.phrame_webui.shares`` removes a Google Drive folder by writing the list
back through ``changes.change()`` -- the same seam the engine's own WebUI and its
REST API use. The rule it depends on is not obvious, and it is the engine's, not
ours:

* a **changed** entry is validated even while its dependency is off, so
  ``drive_folders=""`` **on its own** while Drive is on comes back as a
  ``ChangeError`` -- the Sources tab would show the folder removed and the photos
  arriving anyway;
* an entry that is *becoming* empty keeps its dependency, and an inactive entry
  is not validated at all, so ``{"drive_folders": "", "use_drive": 0}`` in **one**
  change is accepted.

That is why removing the last folder switches Google Drive off in the same change
(:meth:`~.shares.Shares.remove_drive_folder`) and why adding one sends the switch
that turns it on too. Nothing else in the repository would notice if the engine
changed this, so it is pinned here against the real ``ConfigManager``.
"""

from __future__ import annotations

import pytest
from epiframe.config.changes import ChangeError, change
from epiframe.config.manager import ConfigManager
from epiframe.config.paths import CONFIG_FILE_DEFAULT

KEY = "1AbCdEfGhIjKlMnOpQrStUvWxYz"


@pytest.fixture
def config(tmp_path):
    """A frame's configuration, freshly written for every test.

    A fresh one each time because :func:`~.epiframe.config.changes.change` sets
    the values *before* it validates them: a config that has just refused a
    change still carries the refused value in memory.
    """
    return ConfigManager(tmp_path / "config.cfg", CONFIG_FILE_DEFAULT)


def with_drive_on(config: ConfigManager, tmp_path, folders: str = KEY) -> ConfigManager:
    """A configuration with Google Drive on and one folder indexed, on disk.

    Turning the source on also validates ``drive_key_file``, so the frame needs a
    key file to point at -- the default is a bare name that does not exist here.
    Saved, like the engine's own settings change does (:meth:`Frame.
    change_settings` saves what it accepted and nothing else), so the tests below
    can check that a refused change leaves the file untouched.
    """
    key_file = tmp_path / "drive_key.json"
    key_file.write_text("{}", encoding="utf-8")
    change(
        config,
        {"use_drive": 1, "drive_key_file": str(key_file), "drive_folders": folders},
    )
    config.save()
    return config


def test_the_defaults_have_no_drive_and_no_folders(config: ConfigManager) -> None:
    assert config.get("use_drive") == "0"
    assert config.get("drive_folders") == ""


def test_an_empty_folder_list_is_refused_on_its_own(config, tmp_path) -> None:
    """Removing the last folder must not be sent as the list alone: the engine
    validates a changed entry even while its dependency is off."""
    with_drive_on(config, tmp_path)
    with pytest.raises(ChangeError) as refusal:
        change(config, {"drive_folders": ""})
    assert "drive_folders configuration entry is missing!" in str(refusal.value)
    # The value was set before it was checked -- what protects the frame is that
    # nothing was *saved*: a reload reads the folder back, so the change the
    # owner asked for is not there and the photo index is not touched.
    config.reload()
    assert config.get("drive_folders") == KEY
    assert config.get("use_drive") == "1"


def test_an_empty_folder_list_with_the_switch_off_is_accepted(config, tmp_path) -> None:
    """The rule :meth:`~.shares.Shares.remove_drive_folder` relies on: one change
    that empties the list *and* switches the source off."""
    with_drive_on(config, tmp_path)
    result = change(config, {"drive_folders": "", "use_drive": 0})
    assert config.get("drive_folders") == ""
    assert config.get("use_drive") == "0"
    assert set(result.changed) == {"drive_folders", "use_drive"}


def test_one_folder_of_several_can_go(config, tmp_path) -> None:
    """Removing one of several folders leaves a non-empty list, which is a valid
    value whatever the switch says -- and Drive stays on for the rest."""
    with_drive_on(config, tmp_path, f"{KEY},2DefGhIjKlMnOpQrStUvWxYz012345")
    change(config, {"drive_folders": "2DefGhIjKlMnOpQrStUvWxYz012345"})
    assert config.get("drive_folders") == "2DefGhIjKlMnOpQrStUvWxYz012345"
    assert config.get("use_drive") == "1"


def test_a_folder_can_be_added_while_drive_is_off(config, tmp_path) -> None:
    """``Shares.add_drive_folder`` sends the switch in the same change: a changed
    entry is checked even while its dependency is off, so a folder added to a
    frame with Drive off has to arrive together with the switch that turns it
    on -- otherwise the folder alone would be refused."""
    key_file = tmp_path / "drive_key.json"
    key_file.write_text("{}", encoding="utf-8")
    change(config, {"drive_folders": KEY, "use_drive": 1, "drive_key_file": str(key_file)})
    assert config.get("use_drive") == "1"
    assert config.get("drive_folders") == KEY


def test_turning_drive_on_also_checks_the_key_file(config) -> None:
    """The switch drags ``drive_key_file`` in with it, and a FILE entry is
    checked while it is active: a frame with no Google Drive key refuses the add
    with the engine's own message, which the Sources tab shows to the owner.
    Pinned because it is the one refusal the phone cannot talk its way out of --
    it needs the key on the frame first."""
    with pytest.raises(ChangeError) as refusal:
        change(config, {"drive_folders": KEY, "use_drive": 1})
    assert "drive_key_file" in str(refusal.value)
