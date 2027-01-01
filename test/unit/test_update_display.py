"""The update screen must actually reach the panel.

The watcher (``phrame-update-display.sh``) shows a full-screen update image
while the updater works: it watches the marker ``phrame-update.sh`` writes
(`/run/phrame/update-in-progress`) and, while the marker exists, takes the
panel over -- it stops the resident ``phrame-fim.service`` and runs the same
``phrame-fim.sh`` wrapper under a transient systemd unit with
``PHRAME_DISPLAY_PHOTO`` pointing at the update image. fim cannot be commanded
to switch files (its command language has no load/open -- only reload/chdir/
next/prev/pushdir), so a second fim on the update image is the mechanism; the
resident fim must keep showing the display target the engine's re-link +
reload protocol owns.

The feature shipped broken twice over -- the service was never enabled, and
the socket commands it tried do not exist -- so these tests pin the whole
chain, because a single missing link silently kills it:

1. the release role enables *and* starts ``phrame-update-display.service``
   (gated on ``fim_display=1`` -- only a fim frame can show the image);
2. the updater restarts the watcher with the release it installs, and never
   restarts the resident fim while the watcher's transient unit holds the
   panel (two fims on one framebuffer fight over the screen);
3. the two scripts agree on the marker path -- a renamed marker in either
   one breaks the link silently;
4. the fim wrapper honours the photo override the watcher passes, and the
   update image exists in the repo to be staged;
5. the watcher hands the panel back on every exit (trap) and on a stale
   marker, so a dead watcher or a dead updater cannot strand the display.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SERVICES = ROOT / "deploy/ansible/roles/release/tasks/services.yml"
UNITS = ROOT / "deploy/ansible/roles/release/tasks/units.yml"
UPDATER = ROOT / "deploy/device/phrame-update.sh"
WATCHER = ROOT / "deploy/device/phrame-update-display.sh"
FIM_WRAPPER = ROOT / "deploy/device/phrame-fim.sh"
UNIT = ROOT / "deploy/device/phrame-update-display.service"
IMAGE = ROOT / "deploy/device/phrame-update.jpg"

UPDATE_DISPLAY = "phrame-update-display.service"
TRANSIENT_UNIT = "phrame-update-fim.service"

MARKER_RE = re.compile(r"^UPDATE_MARKER=(\S+)$", re.MULTILINE)


def _marker(script: Path) -> str:
    match = MARKER_RE.search(script.read_text())
    assert match, f"{script.name}: no UPDATE_MARKER assignment found"
    return match.group(1)


# -- the release role enables and starts it -------------------------------------


def test_the_role_enables_and_starts_the_update_display() -> None:
    """Staging a unit is not enough: without `systemctl enable` the
    [Install] WantedBy= line does nothing and the service never runs --
    the exact bug that kept the update screen invisible."""
    tasks = SERVICES.read_text().split("\n- name: ")
    update_display = [
        task
        for task in tasks
        if task.startswith("Enable and start the update display")
        or task.startswith("Enable the update display without starting")
    ]
    assert len(update_display) == 2, (
        "services.yml must carry both the start and the enable-only variant "
        "of the update-display task (the phrame_start split every other "
        "service uses)"
    )
    started = [task for task in update_display if "state: started" in task]
    assert len(started) == 1, (
        "the update display must be started by the install, not merely enabled for the next boot"
    )
    assert all("enabled: true" in task for task in update_display)


def test_the_update_display_is_gated_on_the_fim_display() -> None:
    """The watcher drives fim; on an fbi frame (fim_display=0) there is
    nothing to show the image on, so the service must stay unenabled there
    -- the same gate the fim service itself uses."""
    text = SERVICES.read_text()
    gated = re.findall(
        r"- name: Enable[^\n]*update display.*?when: fim_display\.stdout \| trim == '1'[^\n]*",
        text,
        re.DOTALL,
    )
    assert len(gated) == 2, (
        "both the start and the enable-only variant of the update-display "
        "task must be gated on fim_display=1"
    )


# -- the updater restarts it with the release, without fighting the watcher ----


def test_the_updater_restarts_the_update_display_after_install() -> None:
    """The watcher runs the release's copy (its script lives in the slot);
    like fim it must be restarted with every install, or it keeps the
    previous release's code."""
    text = UPDATER.read_text()
    restarts = [
        line for line in text.splitlines() if "systemctl restart" in line and UPDATE_DISPLAY in line
    ]
    assert restarts, (
        "the updater must restart phrame-update-display.service after the "
        "install (it is release code, and it is what shows -- and later "
        "clears -- the update screen)"
    )
    # both restart sites (the success path and the failed-install rollback)
    # sit inside a fim_display gate
    lines = text.splitlines()
    for line_no, line in enumerate(lines):
        if UPDATE_DISPLAY in line and "systemctl restart" in line:
            gate = "\n".join(lines[max(0, line_no - 14) : line_no])
            assert "fim_display" in gate or "FIM_DISPLAY" in gate, (
                "the update-display restart must be gated on fim_display=1, "
                "like the fim restart it belongs to"
            )


def test_the_updater_never_restarts_fim_while_the_watcher_holds_it() -> None:
    """The watcher's transient unit owns the panel during an update; a
    `systemctl restart phrame-fim.service` at that moment would start a
    second fim on the same framebuffer. Every resident-fim restart in the
    updater must be skipped while the transient unit is active."""
    text = UPDATER.read_text()
    lines = text.splitlines()
    fim_restarts = [i for i, line in enumerate(lines) if "systemctl restart phrame-fim" in line]
    assert fim_restarts, "the updater restarts the resident fim somewhere"
    for line_no in fim_restarts:
        gate = "\n".join(lines[max(0, line_no - 8) : line_no])
        assert f"is-active --quiet {TRANSIENT_UNIT}" in gate, (
            f"the resident-fim restart must be skipped while {TRANSIENT_UNIT} holds the panel"
        )


# -- the marker contract between the two scripts --------------------------------


def test_both_scripts_agree_on_the_marker_path() -> None:
    assert _marker(UPDATER) == _marker(WATCHER), (
        "phrame-update.sh writes the marker and phrame-update-display.sh "
        "watches it; a path that differs in either one silently breaks the "
        "update screen"
    )
    assert _marker(UPDATER) == "/run/phrame/update-in-progress"


# -- the takeover mechanism ------------------------------------------------------


def test_the_watcher_takes_fim_over_with_a_transient_unit() -> None:
    """fim cannot be commanded to switch files, so the watcher runs a second
    fim -- through the same wrapper script (one copy of fim's environment)
    under a transient systemd unit, and it must stop the resident service
    first (the command listener's port must be released; two fims on one
    framebuffer fight)."""
    text = WATCHER.read_text()
    assert "systemd-run --unit=phrame-update-fim --collect" in text, (
        "the update-image fim must run under a transient unit, so stopping "
        "it tears down fim and its listener together (no orphaned listener "
        "holding port 9999)"
    )
    assert "PHRAME_DISPLAY_PHOTO=$UPDATE_IMAGE" in text, (
        "the takeover must point the wrapper at the update image through "
        "the PHRAME_DISPLAY_PHOTO override"
    )
    takeover = text[text.index("takeover() {") :]
    takeover = takeover.split("\n}")[0]
    assert 'systemctl stop "$FIM_SERVICE"' in takeover, (
        "the resident fim service must be stopped before the transient one starts"
    )
    restore = text[text.index("restore() {") :]
    restore = restore.split("\n}")[0]
    assert 'systemctl stop "$UPDATE_FIM_UNIT"' in restore and (
        'systemctl start "$FIM_SERVICE"' in restore
    ), "the restore must stop the transient unit and start the resident service back"


def test_the_watcher_never_strands_the_display() -> None:
    """Whatever kills the watcher (an error under `set -e`, a stop, a
    signal), the resident display must come back; and a marker left behind
    by a dead updater must not pin the update screen forever."""
    text = WATCHER.read_text()
    assert "trap cleanup EXIT" in text, (
        "an exit trap must hand the panel back when the watcher dies"
    )
    assert "STALE_SECONDS" in text, (
        "a stale marker (the updater died before its cleanup trap) must be "
        "treated as abandoned, not watched forever"
    )
    stale = re.search(r"STALE_SECONDS=(\d+)", text)
    assert stale and 1800 <= int(stale.group(1)) <= 4 * 3600, (
        "the staleness threshold must comfortably exceed a full update "
        "(converge + install + health gate) while still un-sticking a dead "
        "updater"
    )


def test_the_fim_wrapper_honours_the_photo_override() -> None:
    text = FIM_WRAPPER.read_text()
    assert 'PHOTO="${PHRAME_DISPLAY_PHOTO:-/var/lib/phrame/data/photo.jpg}"' in text, (
        "phrame-fim.sh must let the watcher override the display target; "
        "without it the takeover would duplicate (and drift from) the "
        "wrapper's environment"
    )


def test_the_update_image_exists_and_is_staged() -> None:
    """The watcher loads the staged path; the release role stages the image
    from the repo into the slot."""
    assert IMAGE.exists(), "deploy/device/phrame-update.jpg is missing"
    units = UNITS.read_text()
    assert "deploy/device/phrame-update.jpg" in units, (
        "the release role must stage the update image into the slot"
    )


def test_the_unit_runs_the_staged_script() -> None:
    unit = UNIT.read_text()
    assert "ExecStart=/usr/local/bin/phrame-update-display.sh" in unit
    assert "WantedBy=phrame.target" in unit, (
        "the frame's units live under phrame.target so a maintenance boot does not run them"
    )
    assert f"name: {UPDATE_DISPLAY}" in UNITS.read_text(), (
        "the release role must stage the unit into the slot"
    )
