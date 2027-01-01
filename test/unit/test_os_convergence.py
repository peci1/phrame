"""The update cycle must not re-converge the OS on every cycle, and must not
stage ansible's module files on the SD card.

A steady-state cycle (the app is already current) used to run the whole
``--tags os`` playbook anyway -- minutes of small tasks on a Zero W for a
run that changes nothing, on top of the six-hour timer. Two rules keep the
cycle cheap, and these tests pin them:

1. ``phrame-update.sh`` records the release it converged on and skips the
   playbook when the target release already matches (a new tag re-converges,
   a failed run retries, removing the marker forces one, and a ``--check``
   run never records the marker);
2. ansible's per-task staging goes to tmpfs -- ``ansible_remote_tmp`` in the
   inventory, ``ANSIBLE_LOCAL_TEMP`` in the units -- never ``~/.ansible/tmp``
   on the card (the card has already shown bad blocks; ADR 0018's write
   budget belongs to the release tree).

Plus one latent bug these tests keep fixed: the device-file ``src:``
templates resolve the checkout through the ``phrame_checkout`` group var,
whose fallback (``playbook_dir + '/../..'``) must land on the checkout root
+ ``/deploy/device/...`` -- an earlier inline form stopped one level short
and every such task failed with "Could find or be found on the controller"
the first time the playbook ran from a verified checkout.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

UPDATER = ROOT / "deploy/device/phrame-update.sh"
UPDATE_UNIT = ROOT / "deploy/device/phrame-update.service"
BOOTSTRAP_UNIT = ROOT / "deploy/device/phrame-bootstrap.service"
INVENTORY = ROOT / "deploy/ansible/inventory/localhost.ini"

TMPFS = "/tmp/ansible-tmp"

# the role task files whose `src:` templates copy device files out of the
# checkout; they must reference phrame_checkout, never an inline fallback
CHECKOUT_TASKS = (
    ROOT / "deploy/ansible/roles/tweaks/tasks/sysctl-console.yml",
    ROOT / "deploy/ansible/roles/tweaks/tasks/sd-budget.yml",
    ROOT / "deploy/ansible/roles/base/tasks/image-bootstrap.yml",
)

GROUP_VARS = ROOT / "deploy/ansible/group_vars/phrame_frames.yml"

SRC_RE = re.compile(r'src:\s*"\{\{\s*(\w+)\s*\}\}(/\S*)"')


def _updater_text() -> str:
    return UPDATER.read_text()


# -- the convergence marker ---------------------------------------------------


def test_convergence_is_marker_guarded() -> None:
    text = _updater_text()
    assert "OS_CONVERGED_MARKER=" in text, (
        "the updater must record the converged release; without the marker "
        "every cycle re-runs the whole --tags os playbook on the slow SD"
    )
    converge = text[text.index("converge_os() {") :]
    converge = converge.split("\n}")[0]
    assert "OS_CONVERGED_MARKER" in converge
    assert "${VERSION}" in converge, (
        "the skip check must compare against the target release, not a "
        "boolean: a new tag has to re-converge"
    )
    # the marker is written only after a successful real run
    write = converge.index('echo "${VERSION}" >"${OS_CONVERGED_MARKER}"')
    assert "run_playbook --tags os" in converge[:write], (
        "the marker must be written only after the playbook succeeded"
    )
    assert "(DRY_RUN)" in converge[:write], (
        "a --check run proves nothing about the real state and must not record the marker"
    )


def test_a_failed_convergence_leaves_no_marker() -> None:
    """Convergence is best-effort, but a failed run must retry: the failed
    path returns before the marker is written."""
    text = _updater_text()
    assert "converge_os ||" in text, (
        "the converge_os call must tolerate failure (|| log WARNING), so a "
        "broken OS playbook cannot block application updates"
    )
    converge = text[text.index("converge_os() {") :]
    converge = converge.split("\n}")[0]
    failure = converge.index("return 1")
    write = converge.index('echo "${VERSION}"')
    assert failure < write, (
        "the failed-run path must return before the marker is written, so the next cycle retries"
    )


# -- ansible staging on tmpfs -------------------------------------------------


def test_inventory_pins_remote_tmp_to_tmpfs() -> None:
    assert f"ansible_remote_tmp={TMPFS}" in INVENTORY.read_text()


def test_units_stage_ansible_on_tmpfs() -> None:
    for unit in (UPDATE_UNIT, BOOTSTRAP_UNIT):
        assert f"Environment=ANSIBLE_LOCAL_TEMP={TMPFS}" in unit.read_text(), (
            f"{unit.name} must keep ansible's local staging off the SD card"
        )


# -- the checkout resolves to the checkout root -------------------------------


def test_phrame_checkout_falls_back_to_the_checkout_root() -> None:
    """``phrame_checkout`` is the single resolution point for the device-file
    sources: the run's ``phrame_repo_root``, or the playbook's own location
    two levels up. The fallback must land on the checkout root -- an earlier
    inline form stopped one level short (deploy/ansible + '/../device') and
    every such task failed with "Could find or be found on the controller"
    the first time the playbook ran from a verified checkout."""
    text = GROUP_VARS.read_text()
    assert "phrame_repo_root | default('')" in text
    assert "playbook_dir + '/../..'" in text


def test_the_device_file_src_templates_exist() -> None:
    """Every device-file ``src:`` must reference ``phrame_checkout`` and point
    at a file that exists under the checkout root; no task file may carry an
    inline fallback expression again."""
    checked = 0
    for task in CHECKOUT_TASKS:
        for match in SRC_RE.finditer(task.read_text()):
            var, tail = match.group(1), match.group(2)
            assert var == "phrame_checkout", (
                f"{task.name}: src must reference phrame_checkout, got {var}"
            )
            target = ROOT / "deploy/ansible" / ".." / ".." / tail.lstrip("/")
            assert target.resolve().exists(), f"{task.name}: src resolves to the missing {tail}"
            checked += 1
    assert checked >= 6, "the device-file task files must still carry their srcs"


def test_no_inline_checkout_fallbacks_remain() -> None:
    """The fallback lives in group_vars only: a task file that re-inlines it
    can drift from the one definition (and the short one level-up form is the
    bug this replaces)."""
    for task in CHECKOUT_TASKS:
        assert "playbook_dir" not in task.read_text(), (
            f"{task.name}: inline checkout fallback -- use phrame_checkout"
        )
