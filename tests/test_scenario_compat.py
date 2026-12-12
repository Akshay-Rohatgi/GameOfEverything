"""Version-1 packages exported by earlier code still load and replay.

The fixtures under tests/fixtures/packages/ were exported, unmodified, by the
scenario code at the commit named in each directory:
  8c0eeea  first deterministic loot slice (SSH only)
  21788da  after cron escalation, before atom-backed components
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from goe.scenario.models import ActorProgram
from goe.scenario.package import load_package
from goe.scenario.package import test_scenario as replay_scenario

PACKAGES = Path(__file__).parent / "fixtures/packages"
SSH_V1 = PACKAGES / "staff_policy_ssh_v1_8c0eeea"
ROOT_V1 = PACKAGES / "staff_policy_ssh_root_v1_21788da"


@pytest.mark.parametrize("package", [SSH_V1, ROOT_V1], ids=lambda p: p.name)
def test_old_package_loads_with_recorded_components(package):
    spec, components = load_package(package)
    assert json.loads((package / "manifest.json").read_text()) == {"format": "goe.scenario", "version": 1}
    for component in components:
        directory = package / "components" / component.component
        assert component.deploy_script == (directory / "deploy.sh").read_text()
        assert component.readiness_command == (directory / "readiness.sh").read_text().strip()
    assert [c.component for c in components] == [
        t["component"] for t in json.loads((package / "construction-inputs.json").read_text())["tasks"]]


@pytest.mark.parametrize("package", [SSH_V1, ROOT_V1], ids=lambda p: p.name)
def test_old_actor_program_still_parses(package):
    program = ActorProgram.model_validate_json((package / "actor-program.json").read_text())
    assert program.actions


def test_old_ssh_package_replays_in_the_simulated_environment(tmp_path):
    from tests.test_scenario import SimulatedEnvironment

    copy = tmp_path / "pkg"
    shutil.copytree(SSH_V1, copy)  # replay writes its report into the package
    report = replay_scenario(copy, env_factory=SimulatedEnvironment)
    assert report.success, report.model_dump_json(indent=2)
    assert report.objectives[0].evidence[0].outputs["access"]["principal"] == "callie"


def test_tampered_old_package_is_still_rejected(tmp_path):
    copy = tmp_path / "pkg"
    shutil.copytree(SSH_V1, copy)
    inputs = json.loads((copy / "construction-inputs.json").read_text())
    inputs["resolved_inputs"]["account_password"] = "not-derived"
    (copy / "construction-inputs.json").write_text(json.dumps(inputs))
    with pytest.raises(ValueError, match="inconsistent"):
        load_package(copy)


@pytest.mark.docker
def test_old_root_package_replays_to_root_in_docker(tmp_path):
    import docker

    try:
        docker.from_env().ping()
    except docker.errors.DockerException as exc:
        pytest.skip(f"Docker daemon unavailable: {exc}")
    copy = tmp_path / "pkg"
    shutil.copytree(ROOT_V1, copy)
    report = replay_scenario(copy)
    assert report.success, report.model_dump_json(indent=2)
    assert {o.objective: o.met for o in report.objectives} == {
        "access_as_callie": True, "execute_as_root": True}
