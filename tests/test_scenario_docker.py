"""Real attacker-to-target SSH acceptance and cleanup, without model calls."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

from goe.container.topology_environment import TopologyEnvironment
from goe.scenario.actor import execute_progression
from goe.scenario.compiler import actor_program, load_scenario
from goe.scenario.package import (
    deploy_and_execute, export_package, run_scenario, test_scenario as replay_scenario,
)

pytestmark = pytest.mark.docker
FIXTURE = Path(__file__).parent / "fixtures/scenarios/staff_policy_ssh.yaml"
OR_FIXTURE = Path(__file__).parent / "fixtures/scenarios/staff_policy_or_credential.yaml"


@pytest.fixture
def docker_client():
    import docker
    try:
        client = docker.from_env()
        client.ping()
    except docker.errors.DockerException as exc:
        pytest.skip(f"Docker daemon unavailable: {exc}")
    yield client
    client.close()


def tracking_factory(environments):
    def factory(topology, scope):
        env = TopologyEnvironment(topology, scope=scope)
        environments.append(env)
        return env
    return factory


def assert_cleaned(client, environments):
    for env in environments:
        assert not client.containers.list(all=True, filters={"name": f"goe_chain_{env._scope}"})
        assert not client.containers.list(all=True, filters={"name": f"goe_chain_attacker_{env._scope}"})
        assert not client.networks.list(names=[f"goe_chain_net_{env._scope}"])


def test_fixture_authenticates_as_callie_and_replays_without_models(docker_client, tmp_path):
    environments = []
    factory = tracking_factory(environments)
    output = tmp_path / "scenario"
    with patch("goe.bedrock.call", side_effect=AssertionError("model call")):
        report = run_scenario(FIXTURE, output, env_factory=factory)
        assert report.success, report.model_dump_json(indent=2)
        before = (output / "construction-inputs.json").read_text()
        with patch("goe.scenario.construction.secrets.choice", side_effect=AssertionError("regeneration")):
            replay = replay_scenario(output, env_factory=factory)
        assert replay.success, replay.model_dump_json(indent=2)
    assert (output / "construction-inputs.json").read_text() == before
    assert len(report.state.acquisitions) == len(replay.state.acquisitions) == 4
    assert report.objectives[0].evidence[0].outputs["access"]["principal"] == "callie"
    assert_cleaned(docker_client, environments)


@pytest.mark.parametrize("clue", ["policy", "directory"])
def test_removing_a_deployed_clue_blocks_the_intended_route(docker_client, tmp_path, clue):
    from goe.runtimes.registry import get_registry

    scenario = load_scenario(FIXTURE)
    output, components = export_package(scenario, tmp_path / "scenario")
    portal = next(c for c in components if c.component == "portal")
    # Remove the actual served clue while leaving the real account/SSH service
    # configured with the original derived password.
    portal.artifact.source_files["app.py"] = portal.artifact.source_files["app.py"].replace(
        f"@app.get('/{clue}')", f"@app.get('/removed_{clue}')")
    portal.deploy_script = get_registry().deploy("flask", portal.artifact)
    environments = []
    report = deploy_and_execute(scenario, components, output,
                                env_factory=tracking_factory(environments))
    assert all(d.passed for d in report.deployment), report.error
    assert not report.success
    assert "derive_passwords" not in report.state.attempted_actions
    assert not any(e.loot == "callie_ssh_access" for e in report.state.inventory)
    assert_cleaned(docker_client, environments)


def test_incorrect_password_does_not_earn_ssh_capability(docker_client, tmp_path):
    scenario = load_scenario(FIXTURE)
    output, components = export_package(scenario, tmp_path / "scenario")
    environments = []
    env = tracking_factory(environments)(scenario, scope=f"scenario_{uuid.uuid4().hex[:12]}")
    try:
        env.setup()
        for component in components:
            code, stdout, stderr = env.deploy_system(
                component.system, component.deploy_script, restart_services=False)
            assert code == 0, stdout + stderr
            assert env.exec_in(component.system, component.readiness_command)[0] == 0
        program = actor_program(scenario)
        # The clues produce valid candidates, then a corrupt acquired rule
        # demonstrates that builder credentials are never substituted as an answer.
        from goe.executor.runner import run

        def altered_rule(procedure, environment, context):
            result = run(procedure, environment, context)
            for step in result.steps:
                if "rule" in step.outputs:
                    value = json.loads(step.outputs["rule"])
                    value["parameters"]["suffix"] = "definitely_wrong"
                    step.outputs["rule"] = json.dumps(value)
            return result

        report = execute_progression(program, env, altered_rule)
        assert not report.success
        assert "authenticate_callie" in report.state.attempted_actions
        assert not any(e.loot == "callie_ssh_access" for e in report.state.inventory)
    finally:
        env.teardown()
    assert_cleaned(docker_client, environments)


def test_alternative_credential_document_alone_reaches_ssh_for_real(docker_client, tmp_path):
    import yaml

    from goe.scenario.models import ScenarioSpec

    data = yaml.safe_load(OR_FIXTURE.read_text())
    # Keep the credential_document component deployed, but drop the
    # policy/staff discovery route so only the leaked document is exercised.
    data["actions"] = [a for a in data["actions"]
                       if a["id"] in ("fetch_leaked_credentials", "authenticate_callie")]
    scenario = ScenarioSpec.model_validate(data)
    output, components = export_package(scenario, tmp_path / "scenario")
    environments = []
    report = deploy_and_execute(scenario, components, output,
                                env_factory=tracking_factory(environments))
    assert report.success, report.model_dump_json(indent=2)
    assert [a.action for a in report.actions] == ["fetch_leaked_credentials", "authenticate_callie"]
    assert report.objectives[0].evidence[0].outputs["access"]["principal"] == "callie"
    assert_cleaned(docker_client, environments)


def test_failed_real_deployment_cleans_up_without_acquiring_loot(docker_client, tmp_path):
    scenario = load_scenario(FIXTURE)
    output, components = export_package(scenario, tmp_path / "scenario")
    components[0].deploy_script = "#!/bin/bash\nexit 31\n"
    environments = []
    report = deploy_and_execute(scenario, components, output,
                                env_factory=tracking_factory(environments))
    assert not report.success
    assert report.error
    assert report.state.inventory == []
    assert report.state.acquisitions == []
    assert_cleaned(docker_client, environments)


def _break_route(components, component_id, route):
    """Rename a deployed HTTP route so that clue/document is really unavailable."""
    from goe.runtimes.registry import get_registry

    component = next(c for c in components if c.component == component_id)
    source = component.artifact.source_files["app.py"]
    assert f"@app.get('/{route}')" in source
    component.artifact.source_files["app.py"] = source.replace(
        f"@app.get('/{route}')", f"@app.get('/removed_{route}')")
    component.deploy_script = get_registry().deploy("flask", component.artifact)


def _or_package(tmp_path, rename_fetch=False):
    import yaml

    from goe.scenario.models import ScenarioSpec

    data = yaml.safe_load(OR_FIXTURE.read_text())
    if rename_fetch:
        # Sorts after authenticate_callie, so the failed login happens first.
        next(a for a in data["actions"] if a["id"] == "fetch_leaked_credentials")["id"] = "zz_fetch_leaked_credentials"
    scenario = ScenarioSpec.model_validate(data)
    output, components = export_package(scenario, tmp_path / "scenario")
    return scenario, output, components


def test_both_deployed_routes_reach_ssh_and_hold_only_acquired_values(docker_client, tmp_path):
    scenario, output, components = _or_package(tmp_path)
    environments = []
    report = deploy_and_execute(scenario, components, output,
                                env_factory=tracking_factory(environments))
    assert report.success, report.model_dump_json(indent=2)
    assert report.objectives[0].evidence[0].action == "authenticate_callie"
    assert report.state.inventory and all(e.evidence is not None for e in report.state.inventory)
    password = json.loads((output / "construction-inputs.json").read_text())["resolved_inputs"]["account_password"]
    assert password not in actor_program(scenario).model_dump_json()
    assert_cleaned(docker_client, environments)


def test_both_credential_routes_unavailable_never_grant_ssh(docker_client, tmp_path):
    scenario, output, components = _or_package(tmp_path)
    _break_route(components, "portal", "policy")
    _break_route(components, "leaked_credentials", "credentials")
    environments = []
    report = deploy_and_execute(scenario, components, output,
                                env_factory=tracking_factory(environments))
    assert all(d.passed for d in report.deployment), report.error
    assert not report.success
    assert not any(e.loot == "callie_ssh_access" for e in report.state.inventory)
    assert "authenticate_callie" not in report.state.attempted_actions
    assert_cleaned(docker_client, environments)


def test_late_valid_credentials_recover_from_a_real_failed_login(docker_client, tmp_path):
    from goe.executor.runner import run

    scenario, output, components = _or_package(tmp_path, rename_fetch=True)

    def wrong_rule(procedure, environment, context):
        result = run(procedure, environment, context)
        for step in result.steps:
            if "rule" in step.outputs:
                value = json.loads(step.outputs["rule"])
                value["parameters"]["suffix"] = "definitely_wrong"
                step.outputs["rule"] = json.dumps(value)
        return result

    environments = []
    report = deploy_and_execute(scenario, components, output,
                                env_factory=tracking_factory(environments),
                                procedure_runner=wrong_rule)
    assert report.success, report.model_dump_json(indent=2)
    logins = [a for a in report.actions if a.action == "authenticate_callie"]
    assert [a.passed for a in logins] == [False, True]
    entry = next(e for e in report.state.inventory if e.loot == "password_candidates")
    assert [c.action for c in entry.contributions] == ["derive_passwords", "zz_fetch_leaked_credentials"]
    names = {p.name for p in (output / "executed-procedures").iterdir()}
    assert {"authenticate_callie.yaml", "authenticate_callie-attempt2.yaml"} <= names
    # Real sshpass reports the rejection, so the retry skipped the bad password.
    assert report.state.failed_logins == {"office/callie": ["Callie.Riveradefinitely_wrong"]}
    assert_cleaned(docker_client, environments)
