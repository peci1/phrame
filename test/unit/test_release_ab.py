"""The A/B install must never leave the frame unbootable.

The bench frame was stranded in rescue mode by an update that died mid-
playbook: the release role flipped the ``/opt/phrame/current`` symlink
*before* the slot was fully staged, so the failure left the whole
default-target chain (default.target -> phrame.target ->
current/units/phrame.target) pointing at a half-built slot, and the next
boot had no resolvable target.

Two structural rules prevent that, and these tests pin them:

1. the release role flips ``current`` **last** -- in services.yml, right
   before the services are started -- so a failure anywhere earlier leaves
   ``current`` on the previous slot;
2. ``phrame-update.sh`` restores the previous slot when the install
   playbook aborts (belt-and-braces for failures after the flip, or an
   older release role), and falls back to a maintenance boot when there is
   no complete previous slot.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

RELEASE_DIR = ROOT / "deploy/ansible/roles/release/tasks"
INSTALL = RELEASE_DIR / "install.yml"
LINK = RELEASE_DIR / "link.yml"
UNITS = RELEASE_DIR / "units.yml"
SERVICES = RELEASE_DIR / "services.yml"
UPDATER = ROOT / "deploy/device/phrame-update.sh"

# the task declaration, not the prose: comments may *mention* the flip
FLIP_TASK = "- name: Point the A/B symlink at the slot"


def test_the_flip_task_lives_in_services_yml_only() -> None:
    assert FLIP_TASK in SERVICES.read_text(), (
        "the A/B flip must stay in services.yml, at the end of the role"
    )
    for path in (INSTALL, LINK, UNITS):
        assert FLIP_TASK not in path.read_text(), (
            f"{path.name} must not flip the A/B symlink: a mid-role failure "
            "would leave `current` on a half-built slot"
        )


def test_the_flip_points_current_at_the_slot() -> None:
    text = SERVICES.read_text()
    flip = text[text.index(FLIP_TASK) :]
    block = flip.split("\n\n")[0]
    assert 'src: "{{ phrame_release_dir }}"' in block
    assert 'dest: "{{ phrame_current }}"' in block
    assert "state: link" in block


def test_the_flip_precedes_the_first_service_start() -> None:
    """The first `state: started` task is the first one that resolves
    `current` at runtime; flipping after it would start the services on the
    old slot (or, on a fresh frame, on a dangling symlink)."""
    text = SERVICES.read_text()
    flip_at = text.index(FLIP_TASK)
    start_at = text.index("state: started")
    assert flip_at < start_at, (
        "the A/B flip must come before the first service start in services.yml"
    )


def test_the_updater_restores_the_previous_slot_on_install_failure() -> None:
    text = UPDATER.read_text()
    # the install failure path (the `|| { ... }` block after the playbook)
    failure_block = text[text.index('fail "engine build failed') :]
    assert 'ln -sfn "${PREV}" "${CURRENT}"' in failure_block, (
        "a failed install must restore the previous slot when it is complete"
    )
    assert "systemctl daemon-reload" in failure_block
    # completeness guard: only a slot that carries its units can be booted
    assert '-f "${PREV}/units/phrame-engine.service"' in failure_block
    # the restart list must cover every service the updater manages, fim
    # included (same conditional read of config.cfg as the health-gate path)
    assert "systemctl restart phrame-fim.service" in failure_block


def test_the_updater_falls_back_to_a_maintenance_boot() -> None:
    """With no complete previous slot (fresh install) there is nothing to
    restore; the frame must still boot -- into multi-user.target, not a
    dangling target chain."""
    failure_block = UPDATER.read_text()[UPDATER.read_text().index('fail "engine build failed') :]
    assert "/lib/systemd/system/multi-user.target" in failure_block
    assert "/etc/systemd/system/default.target" in failure_block


def test_a_failed_install_is_not_blacklisted() -> None:
    """Install failures are often transient (pip network, full disk) and the
    frame stays healthy on the old slot, so the release is retried next
    cycle -- only health-gate failures go into the failed list."""
    failure_block = UPDATER.read_text()[UPDATER.read_text().index('fail "engine build failed') :]
    assert "${FAILED}" not in failure_block.split("WEB_PORT=")[0]
