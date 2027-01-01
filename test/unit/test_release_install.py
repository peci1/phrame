"""The release slot must be created complete.

The bench frame's update died copying the plugin trees: the engine tarball
ships only ``epiframe/``, so the slot's ``plugins/`` and ``src/`` content
directories have to be created by the role -- the ansible migration dropped
the old ``setup.sh``'s ``install -d "${REL_PLUGINS}" "${REL_SRC}"``, and
every ``cp -a`` into the slot then failed on the missing parent directory.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

INSTALL = ROOT / "deploy/ansible/roles/release/tasks/install.yml"


def test_the_slot_content_directories_are_created() -> None:
    """plugins/ and src/ must exist before the plugin/daemon/vendor copies
    land in them."""
    text = INSTALL.read_text()
    create = text[text.index("- name: Create the slot directory") :]
    block = create.split("\n\n")[0]
    assert "{{ phrame_release_dir }}/plugins" in block, (
        "the slot's plugins/ directory must be created (the engine tarball "
        "ships only epiframe/)"
    )
    assert "{{ phrame_release_dir }}/src" in block, (
        "the slot's src/ directory must be created for the daemon packages"
    )
    # the copies must come after the creation, or the pin is worthless
    assert text.index("- name: Create the slot directory") < text.index(
        "- name: Copy the plugin trees into the slot"
    )