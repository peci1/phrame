"""First-boot provisioning must work before the application exists (ADR 0005).

A factory-fresh frame has no venv -- the playbook's release role (ADR 0023)
builds it, and that is what the provision unit runs *after*: provisioning
brings the network up so the bootstrap can pull the repository. So
provisioning has to run on the system python when no venv exists, which is
only safe while its code imports nothing beyond the standard library, ``segno``
and Pillow.

These tests pin exactly that contract: the interpreter choice, the unit that
selects it, the image that installs it, and -- the load-bearing one -- the
import list. A provisioning change that reaches for a venv-only dependency
would otherwise fail on a frame with no network, the one moment nobody can fix
it remotely.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

WRAPPER = ROOT / "deploy/device/phrame-provision.sh"
UNIT = ROOT / "provision/phrame_provision/phrame-provision.service"
BOOTSTRAP_UNIT = ROOT / "deploy/device/phrame-bootstrap.service"
# The image path is the playbook (ADR 0023): the base role's image-only tasks
# install the bootstrap + provisioning into the offline chroot, and the package
# lists live in one place (group_vars) for image and field runs alike.
IMAGE_BOOTSTRAP = ROOT / "deploy/ansible/roles/base/tasks/image-bootstrap.yml"
GROUP_VARS = ROOT / "deploy/ansible/group_vars/phrame_frames.yml"
RELEASE_SERVICES = ROOT / "deploy/ansible/roles/release/tasks/services.yml"
RELEASE_UNITS = ROOT / "deploy/ansible/roles/release/tasks/units.yml"
PROVISION = ROOT / "provision/phrame_provision"

# What the image installs with apt for the pre-venv run, and all that
# provisioning may import. Adding to the right-hand set means adding the package
# to phrame_provisioning_packages in group_vars in the same change.
SYSTEM_PACKAGES = {"segno", "PIL"}


def _run_wrapper(venv: Path, system: Path, src: Path) -> str:
    """Run the wrapper and return what the chosen interpreter printed."""
    result = subprocess.run(  # noqa: S603 - the script under test
        ["bash", str(WRAPPER)],
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin",
            "PHRAME_PROVISION_PYTHON": str(venv),
            "PHRAME_PROVISION_SYSTEM_PYTHON": str(system),
            "PHRAME_PROVISION_SRC": str(src),
        },
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _fake_python(path: Path, marker: str) -> None:
    """A stand-in interpreter: prints who ran it and where the tree is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\necho "{marker} ${{PYTHONPATH}}"\n')
    path.chmod(0o755)


def test_the_wrapper_uses_the_venv_once_it_exists(tmp_path: Path) -> None:
    venv = tmp_path / "venv/bin/python"
    system = tmp_path / "usr/bin/python3"
    _fake_python(venv, "venv")
    _fake_python(system, "system")
    assert _run_wrapper(venv, system, tmp_path / "src") == f"venv {tmp_path / 'src'}"


def test_the_wrapper_falls_back_to_the_system_python(tmp_path: Path) -> None:
    """The first-boot case: no venv has ever been built, so the frame must not
    wait for one -- this is what raises the access point."""
    venv = tmp_path / "venv/bin/python"  # deliberately not created
    system = tmp_path / "usr/bin/python3"
    _fake_python(system, "system")
    assert _run_wrapper(venv, system, tmp_path / "src") == f"system {tmp_path / 'src'}"


def test_the_wrapper_honours_a_pythonpath_the_unit_set(tmp_path: Path) -> None:
    """The unit sets PYTHONPATH=/opt/phrame/src; the wrapper must not drop it."""
    venv = tmp_path / "venv/bin/python"
    _fake_python(venv, "venv")
    result = subprocess.run(  # noqa: S603
        ["bash", str(WRAPPER)],
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin",
            "PHRAME_PROVISION_PYTHON": str(venv),
            "PHRAME_PROVISION_SRC": str(tmp_path / "src"),
            "PYTHONPATH": "/opt/phrame/src",
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"venv {tmp_path / 'src'}:/opt/phrame/src"


def test_the_wrapper_is_a_shell_script_the_unit_can_run() -> None:
    """Both installers copy it with ``install -m 0755`` (so the repository copy
    need not carry the mode bit, which is why this checks the shebang instead),
    and the unit runs it directly -- a missing file or a wrong interpreter line
    fails the first boot of every frame built from the image."""
    assert WRAPPER.exists(), "deploy/device/phrame-provision.sh is missing"
    assert WRAPPER.read_text().startswith("#!/bin/bash"), "the wrapper needs a bash shebang"


# -- the unit selects the wrapper, and runs before the bootstrap -------------


def _unit_values(path: Path, key: str) -> list[str]:
    """Every value systemd is given for ``key`` in a unit file."""
    values = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith("#") or not line.startswith(f"{key}="):
            continue
        values.extend(line[len(key) + 1 :].split())
    return values


def test_the_unit_runs_the_wrapper_and_not_the_venv_directly() -> None:
    """The whole point of the wrapper: a hardcoded venv path is exactly what
    cannot work on a frame that has no venv yet."""
    starts = _unit_values(UNIT, "ExecStart")
    assert starts == ["/usr/local/bin/phrame-provision.sh"]
    assert "venv" not in " ".join(starts)


def test_the_unit_runs_before_the_bootstrap_that_needs_its_network() -> None:
    before = _unit_values(UNIT, "Before")
    assert "phrame-bootstrap.service" in before, (
        "provisioning must be ordered before the bootstrap: the bootstrap pulls "
        "the repository, which needs the network provisioning raises"
    )
    assert "phrame-engine.service" in before


def test_the_bootstrap_asks_for_provisioning_to_run_first() -> None:
    # the pair is deliberate: whichever unit systemd pulls in first, the order
    # holds, and a fresh frame's Wants= must not resolve to nothing
    assert "phrame-provision.service" in _unit_values(BOOTSTRAP_UNIT, "Wants")
    assert "phrame-provision.service" in _unit_values(BOOTSTRAP_UNIT, "After")


def test_both_units_are_started_by_the_frame_target() -> None:
    bootstrap = IMAGE_BOOTSTRAP.read_text()
    for unit in ("phrame-provision.service", "phrame-bootstrap.service"):
        assert f"phrame.target.wants/{unit}" in bootstrap, (
            f"{unit} is not enabled under phrame.target in the image"
        )
    # a live frame gets it from the release role, which enables it without
    # starting it
    services = RELEASE_SERVICES.read_text()
    assert "Enable provisioning" in services
    assert "phrame-provision.service" in services


# -- both install paths ship it ---------------------------------------------


def test_the_image_installs_provisioning_and_what_it_imports() -> None:
    """A factory-fresh frame must be able to raise its access point before the
    application exists, so the image carries the tree, the unit, the wrapper and
    the two Python packages provisioning imports."""
    packages = GROUP_VARS.read_text()
    for expected in ("python3-segno", "python3-pil", "fonts-dejavu-core"):
        assert expected in packages, f"group_vars no longer lists {expected}"
    text = IMAGE_BOOTSTRAP.read_text()
    for expected in (
        "phrame-provision.sh",
        "phrame-provision.service",
        "/opt/phrame/src",
    ):
        assert expected in text, f"the image bootstrap no longer installs {expected}"


def test_setup_sh_installs_the_wrapper_as_well_as_the_unit() -> None:
    # The wrapper and the unit are staged into the A/B release slot and linked
    # from their stable paths, so a rollback reverts them with the release.
    text = RELEASE_UNITS.read_text()
    assert "deploy/device/phrame-provision.sh" in text
    assert "phrame-provision.service" in text


# -- the import list that makes the system python safe ----------------------


def _imported_roots() -> set[str]:
    """Every top-level module the provisioning code imports, anywhere."""
    roots: set[str] = set()
    for path in sorted(PROVISION.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                roots.add(node.module.split(".")[0])
    return roots


def test_provisioning_imports_nothing_the_image_does_not_install() -> None:
    """The load-bearing test. Provisioning runs on the system python until the
    venv exists, so anything it imports must be installed by apt in the image.
    A new third-party import here fails this test instead of failing on a frame
    with no network -- the one moment that cannot be fixed remotely."""
    third_party = _imported_roots() - set(sys.stdlib_module_names) - {"provision"}
    assert third_party <= SYSTEM_PACKAGES, (
        f"provisioning imports {sorted(third_party - SYSTEM_PACKAGES)}, which the "
        "image does not install for the system python; add the package to "
        "phrame_provisioning_packages in deploy/ansible/group_vars/ or move the "
        "code behind the venv"
    )
