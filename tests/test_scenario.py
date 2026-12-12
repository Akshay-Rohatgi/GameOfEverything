"""Contract, construction, actor separation, package, and CLI tests without Docker."""

from __future__ import annotations

import ast
import base64
import copy
import json
import shlex
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
import yaml
from pydantic import ValidationError

from goe.executor.actions import ActionResult
from goe.executor.runner import ProcedureResult, StepOutcome
from goe.scenario.actor import action_context, execute_progression
from goe.scenario.compiler import actor_program, compile_scenario, load_scenario
from goe.scenario.construction import build_components, resolve_inputs
from goe.scenario.models import ActorState, ScenarioSpec
from goe.scenario.package import export_package, load_package, run_scenario, test_scenario as replay_scenario

FIXTURE = Path(__file__).parent / "fixtures/scenarios/staff_policy_ssh.yaml"
OR_FIXTURE = Path(__file__).parent / "fixtures/scenarios/staff_policy_or_credential.yaml"


@pytest.fixture
def data():
    return yaml.safe_load(FIXTURE.read_text())


@pytest.fixture
def or_data():
    return yaml.safe_load(OR_FIXTURE.read_text())


def spec(data):
    return ScenarioSpec.model_validate(data)


class SimulatedEnvironment:
    """Exercise real Procedure execution against deterministic HTTP/SSH responses."""

    instances = []

    def __init__(self, topology, scope="", fail_deploy=False, fail_readiness=False,
                 fail_setup=False, missing_clue=None, wrong_password=False, wrong_principal=False):
        self.topology = topology
        self.scope = scope
        self.fail_deploy = fail_deploy
        self.fail_readiness = fail_readiness
        self.fail_setup = fail_setup
        self.missing_clue = missing_clue
        self.wrong_password = wrong_password
        self.wrong_principal = wrong_principal
        self.cleaned = False
        self.rule = None
        self.staff = None
        self.credential = None
        self.password = None
        self.deployed = []
        self.commands = []
        self.instances.append(self)

    def setup(self):
        if self.fail_setup:
            raise RuntimeError("setup failed")

    def teardown(self):
        self.cleaned = True

    def deploy_system(self, system, script, *, restart_services=True):
        self.deployed.append(system)
        if self.fail_deploy:
            return 1, "", "deployment failed"
        # Read the actual rendered artifacts, so tests can catch divergence
        # between portal clues and the account password set by construction.
        for line in script.splitlines():
            if "| base64 -d >" not in line:
                continue
            words = shlex.split(line)
            payload = next((w for w in words if len(w) > 30 and w != "base64"), None)
            if payload is None:
                continue
            source = base64.b64decode(payload).decode()
            if words[-1].endswith("/app.py"):
                module = ast.parse(source)
                for statement in module.body:
                    if isinstance(statement, ast.Assign):
                        name = statement.targets[0].id
                        if name in ("RULE", "STAFF", "CREDENTIAL"):
                            value = json.loads(ast.literal_eval(statement.value.args[0]))
                            if name == "RULE":
                                self.rule = value
                            elif name == "STAFF":
                                self.staff = value
                            else:
                                self.credential = value
            elif "chpasswd" in source:
                password_line = next(line for line in source.splitlines() if "chpasswd" in line)
                self.password = shlex.split(password_line)[2].split(":", 1)[1]
        return 0, "deployed", ""

    def exec_in(self, container, command, privileged=False):
        self.commands.append((container, command))
        if container != "attacker":
            return (1, "", "not ready") if self.fail_readiness else (0, "ready", "")
        words = shlex.split(command)
        if words[0] == "curl":
            path = urlparse(words[-1]).path
            if path == self.missing_clue:
                return 0, "HTTP/1.1 404 Not Found\r\n\r\nmissing", ""
            value = {"/policy": self.rule, "/directory": self.staff,
                     "/credentials": [self.credential] if self.credential else None}[path]
            return 0, "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n" + json.dumps(value), ""
        password = words[words.index("sshpass") + 2]
        if password != self.password or self.wrong_password:
            return 5, "", "Permission denied"
        return 0, "jamie\n" if self.wrong_principal else "callie\n", ""


def deployed_program(data, **kwargs):
    scenario = spec(data)
    compiled = compile_scenario(scenario)
    components = build_components(scenario, resolve_inputs(scenario, compiled.build_plan))
    env = SimulatedEnvironment(scenario, **kwargs)
    for component in components:
        assert env.deploy_system(component.system, component.deploy_script)[0] == 0
    return actor_program(scenario), env


def test_compile_derives_graphs_and_dependency_order(data):
    result = compile_scenario(spec(data))
    assert [t.component for t in result.build_plan.tasks] == ["account", "portal", "ssh"]
    assert result.build_plan.tasks[-1].dependencies == ["account"]
    assert result.build_plan.resolved_inputs == {}
    assert "AND" in result.progression_mermaid
    assert "account_password" in result.construction_mermaid
    assert "callie_ssh_access" in result.reachable_loot


@pytest.mark.parametrize("mutate, message", [
    (lambda d: d["components"][0]["consumes"].update(rule="missing"), "consumed value"),
    (lambda d: d["actions"][0]["rewards"][0].update(loot="missing"), "reward loot"),
    (lambda d: d["components"][2].update(depends_on=["missing"]), "requires an account"),
    (lambda d: d["values"][3]["inputs"].update(staff="missing"), "unknown value"),
    (lambda d: d["actions"][0]["implementation"].update(resource="staff_directory"), "resource scope/template"),
    (lambda d: d["components"][0].update(template="arbitrary"), "unsupported template"),
    (lambda d: d["actions"][0]["implementation"].update(mechanism="exec_target"), "unsupported action"),
    (lambda d: d["values"][3].update(transform="eval"), "unsupported derivation"),
    (lambda d: d["objects"][0]["scope"].update(system="missing"), "object system"),
    (lambda d: d["loot"][3]["scope"].update(principal="jamie"), "principal scope"),
    (lambda d: d["actions"][3]["implementation"]["inputs"].update(credentials="staff_records_artifact"), "format/scope"),
    (lambda d: d["actions"][2].update(requires={"loot": "password_rule_knowledge"}), "does not guarantee"),
    (lambda d: d["components"][1]["consumes"].update(password="password_rule"), "password must derive"),
])
def test_invalid_references_bindings_and_mechanisms(data, mutate, message):
    mutate(data)
    with pytest.raises(ValueError, match=message):
        compile_scenario(spec(data))


def test_duplicate_ownership(data):
    duplicate = copy.deepcopy(data["components"][0])
    duplicate["id"] = "duplicate"
    data["components"].append(duplicate)
    with pytest.raises(ValueError, match="duplicate ownership"):
        compile_scenario(spec(data))


def test_scope_mismatch_between_existing_systems(data):
    other = copy.deepcopy(data["systems"][0])
    other.update(id="other", network={**other["network"], "hostname": "other"})
    data["systems"].append(other)
    data["loot"][0]["scope"]["system"] = "other"
    with pytest.raises(ValueError, match="scope mismatch"):
        compile_scenario(spec(data))


@pytest.mark.parametrize("kind", ["construction", "value"])
def test_dependency_cycles(data, kind):
    if kind == "construction":
        data["components"][1]["depends_on"] = ["ssh_service"]
    else:
        data["values"][3]["inputs"]["rule"] = "account_password"
    with pytest.raises(ValueError, match="cycle"):
        compile_scenario(spec(data))


@pytest.mark.parametrize("mutation", [
    lambda d: d.update(version="1"),
    lambda d: d.update(version=2),
    lambda d: d.update(typo=True),
    lambda d: d["components"][0].update(typo=True),
    lambda d: d["systems"][0]["network"].update(typo=True),
    lambda d: d["actions"][0].update(requires={"all": [], "any": []}),
])
def test_versioned_models_are_strict(data, mutation):
    mutation(data)
    with pytest.raises(ValidationError):
        spec(data)


@pytest.mark.parametrize("format", ["{first_name.__class__}", "{first_name[0]}", "{first_name!r}", "{first_name:>20}"])
def test_executable_or_traversing_format_is_rejected_at_validation(data, format):
    data["values"][0]["value"]["format"] = format
    with pytest.raises(ValueError, match="plain named fields"):
        compile_scenario(spec(data))


def test_and_join_requires_both_clues(data):
    data["actions"] = [a for a in data["actions"] if a["id"] != "download_staff"]
    with pytest.raises(ValueError, match="unreachable"):
        compile_scenario(spec(data))


def test_or_alternative_can_satisfy_objective(data):
    data["objectives"][0]["requires"] = {"any": [
        {"all": [{"loot": "password_rule_knowledge"}, {"loot": "staff_records_artifact"}]},
        {"loot": "callie_ssh_access"},
    ]}
    data["actions"] = [a for a in data["actions"] if a["id"] == "read_policy" or a["id"] == "download_staff"]
    compiled = compile_scenario(spec(data))
    assert '"OR"' in compiled.progression_mermaid
    program, env = deployed_program(data)
    report = execute_progression(program, env)
    assert report.success
    assert len(report.objectives[0].evidence) == 2


@pytest.mark.parametrize("policy_first", [True, False])
def test_either_discovery_order_succeeds_with_real_procedures(data, policy_first):
    data["actions"][0]["id"] = "a_policy" if policy_first else "z_policy"
    program, env = deployed_program(data)
    report = execute_progression(program, env)
    assert report.success
    assert len(report.state.acquisitions) == 4
    first = report.actions[0].action
    assert first == ("a_policy" if policy_first else "download_staff")
    assert report.objectives[0].evidence[0].action == "authenticate_callie"
    capability = report.state.inventory[-1]
    assert capability.value == {"system": "office", "principal": "callie", "protocol": "ssh"}


@pytest.mark.parametrize("clue", ["/policy", "/directory"])
def test_incomplete_inventory_blocks_derivation(data, clue):
    program, env = deployed_program(data, missing_clue=clue)
    report = execute_progression(program, env)
    assert not report.success
    assert "derive_passwords" not in report.state.attempted_actions
    assert "authenticate_callie" not in report.state.attempted_actions
    assert len(report.state.inventory) == 1


def test_equivalent_loot_from_another_producer_satisfies_requirements(data):
    equivalent = copy.deepcopy(data["loot"][0])
    equivalent["id"] = "alternate_rule"
    data["loot"].append(equivalent)
    data["actions"][0]["rewards"][0]["loot"] = "alternate_rule"
    program, env = deployed_program(data)
    report = execute_progression(program, env)
    assert report.success
    assert report.state.inventory[1].loot == "alternate_rule"


def test_failed_alternative_is_attempted_once_and_can_be_bypassed(data):
    alternative = copy.deepcopy(data["actions"][0])
    alternative["id"] = "b_alternative"
    data["actions"][0]["id"] = "a_failed"
    data["actions"].append(alternative)
    program, env = deployed_program(data)
    from goe.executor.runner import run

    def runner(procedure, env, context):
        if len([command for _, command in env.commands if "/policy" in command]) == 0 and "/policy" in procedure.procedure[0].action.url:
            env.commands.append(("attacker", "/policy"))
            return ProcedureResult(passed=False, error="primary discovery failed")
        return run(procedure, env, context)

    report = execute_progression(program, env, runner)
    assert report.success
    assert report.state.attempted_actions.count("a_failed") == 1
    assert all(e.action != "a_failed" for e in report.state.acquisitions)


@pytest.mark.parametrize("output", [None, "not json", '"a string"', '{"format":12}', '[]'])
def test_missing_captures_and_invalid_outputs_grant_nothing(data, output):
    program, env = deployed_program(data)

    def runner(procedure, env, context):
        name = next(iter(procedure.procedure[0].outputs))
        return ProcedureResult(passed=True, steps=[
            StepOutcome("fetch", True, "", {} if output is None else {name: output}, ActionResult())
        ])

    report = execute_progression(program, env, runner)
    assert not report.success
    assert report.state.inventory == []
    assert report.state.acquisitions == []


@pytest.mark.parametrize("failure", ["wrong_password", "wrong_principal"])
def test_ssh_failure_never_grants_capability(data, failure):
    program, env = deployed_program(data, **{failure: True})
    report = execute_progression(program, env)
    assert not report.success
    assert not any(e.loot == "callie_ssh_access" for e in report.state.inventory)
    assert len(report.state.acquisitions) == 3


def test_reported_success_without_username_capture_grants_no_access(data):
    program, env = deployed_program(data)
    from goe.executor.runner import run

    def runner(procedure, env, context):
        if procedure.procedure[0].action.type == "exec_attacker":
            return ProcedureResult(passed=True, steps=[])
        return run(procedure, env, context)

    assert not execute_progression(program, env, runner).success


def test_initial_capability_without_successful_acquisition_cannot_win(data):
    data["initial_inventory"] = [{"loot": "callie_ssh_access", "value": {
        "system": "office", "principal": "callie", "protocol": "ssh"}}]
    program, env = deployed_program(data, wrong_password=True)
    report = execute_progression(program, env)
    assert not report.success
    assert report.objectives[0].evidence == []


def test_actor_program_and_context_exclude_builder_answers(data):
    program, env = deployed_program(data)
    context = action_context(program, ActorState())
    for projection in (program, context):
        serialized = projection.model_dump_json()
        assert "resolved_inputs" not in serialized
        assert "Callie.Rivera!2026" not in serialized
        assert "first_name" not in serialized
        assert "parameters" not in serialized
    with pytest.raises(TypeError, match="projection"):
        execute_progression(spec(data), env)


def test_rule_and_staff_changes_affect_deployed_and_acquired_passwords_together(data):
    data["values"][0]["value"]["format"] = "{last_name}_{first_name}_{suffix}"
    data["values"][0]["value"]["parameters"]["suffix"] = "New!"
    data["values"][1]["value"][0]["attributes"]["last_name"] = "Nguyen"
    program, env = deployed_program(data)
    report = execute_progression(program, env)
    assert report.success
    candidates = next(e.value for e in report.state.inventory if e.loot == "password_candidates")
    assert candidates[0]["password"] == env.password == "Nguyen_Callie_New!"


def test_all_component_scripts_are_valid_bash(data, tmp_path):
    scenario = spec(data)
    components = build_components(scenario, resolve_inputs(scenario, compile_scenario(scenario).build_plan))
    for component in components:
        script = tmp_path / f"{component.component}.sh"
        script.write_text(component.deploy_script)
        subprocess.run(["bash", "-n", str(script)], check=True)
        if component.artifact.primary_source == "setup.sh":
            script.write_text(component.artifact.source_files["setup.sh"])
            subprocess.run(["bash", "-n", str(script)], check=True)
        script.write_text(component.readiness_command)
        subprocess.run(["bash", "-n", str(script)], check=True)


def test_export_and_replay_preserve_generated_values_without_model_or_generator_calls(data, tmp_path):
    data["values"].append({"id": "recorded_token", "kind": "generated", "length": 24})
    path = tmp_path / "input.yaml"
    path.write_text(yaml.safe_dump(data))
    output = tmp_path / "package"
    with patch("goe.bedrock.call", side_effect=AssertionError("model call")):
        report = run_scenario(path, output, env_factory=SimulatedEnvironment)
        assert report.success
        before = (output / "construction-inputs.json").read_text()
        with patch("goe.scenario.construction.secrets.choice", side_effect=AssertionError("regeneration")):
            replay = replay_scenario(output, env_factory=SimulatedEnvironment)
    assert replay.success
    assert len(replay.state.acquisitions) == 4
    assert (output / "construction-inputs.json").read_text() == before
    expected = ["scenario.yaml", "manifest.json", "actor-program.json", "construction.mmd",
                "progression.mmd", "components/account/artifact.json", "components/portal/deploy.sh",
                "actions/authenticate_callie.yaml", "execution-report.json"]
    assert all((output / p).exists() for p in expected)
    assert "Callie.Rivera!2026" not in (output / "actions/authenticate_callie.yaml").read_text()
    recorded = json.loads((output / "execution-report.json").read_text())
    assert recorded["objectives"][0]["evidence"][0]["action"] == "authenticate_callie"
    assert SimulatedEnvironment.instances[-1].cleaned


@pytest.mark.parametrize("failure", ["fail_deploy", "fail_readiness", "fail_setup"])
def test_failed_construction_grants_nothing_and_always_cleans_up(data, tmp_path, failure):
    def factory(topology, scope):
        return SimulatedEnvironment(topology, scope, **{failure: True})
    report = run_scenario(FIXTURE, tmp_path / "package", env_factory=factory)
    assert not report.success
    assert report.state.inventory == []
    assert report.state.acquisitions == []
    assert report.actions == []
    assert report.error
    assert SimulatedEnvironment.instances[-1].cleaned
    assert (tmp_path / "package/execution-report.json").exists()


def test_failed_progression_cleans_up_and_replay_starts_fresh(tmp_path):
    def factory(topology, scope):
        return SimulatedEnvironment(topology, scope, missing_clue="/policy")
    output = tmp_path / "package"
    report = run_scenario(FIXTURE, output, env_factory=factory)
    assert not report.success
    assert SimulatedEnvironment.instances[-1].cleaned
    assert replay_scenario(output, env_factory=SimulatedEnvironment).success


def test_replay_rejects_inconsistent_recorded_credentials(data, tmp_path):
    output, _ = export_package(spec(data), tmp_path / "package")
    path = output / "construction-inputs.json"
    recorded = json.loads(path.read_text())
    recorded["resolved_inputs"]["account_password"] = "different"
    path.write_text(json.dumps(recorded))
    with pytest.raises(ValueError, match="inconsistent"):
        load_package(output)


def test_cli_validate_never_sets_up_docker_or_calls_models(monkeypatch, capsys):
    from goe.flow.__main__ import main
    monkeypatch.setattr(sys, "argv", ["goe", "scenario", "validate", str(FIXTURE)])
    with patch("goe.container.topology_environment.TopologyEnvironment.setup",
               side_effect=AssertionError("Docker call")), patch("goe.bedrock.call",
               side_effect=AssertionError("model call")):
        main()
    output = capsys.readouterr().out
    assert "Scenario valid" in output
    assert output.count("flowchart TD") == 2


# -- Alternative deployed credential route (credential_document) --

def test_credential_document_component_compiles_with_equivalent_route(or_data):
    result = compile_scenario(spec(or_data))
    assert "fetch_leaked_credentials" in result.progression_mermaid
    assert "callie_ssh_access" in result.reachable_loot


def test_credential_document_must_reuse_the_account_username_and_password(or_data):
    leaked = next(c for c in or_data["components"] if c["template"] == "credential_document")
    leaked["consumes"]["password"] = "account_username"
    with pytest.raises(ValueError, match="reuse the account's username and password"):
        compile_scenario(spec(or_data))


def test_credential_document_port_must_be_declared_on_its_system(or_data):
    leaked = next(c for c in or_data["components"] if c["template"] == "credential_document")
    leaked["port"] = 9999
    with pytest.raises(ValueError, match="credential document port must be declared"):
        compile_scenario(spec(or_data))


def test_both_credential_routes_unavailable_is_unreachable(or_data):
    or_data["actions"] = [a for a in or_data["actions"]
                          if a["id"] not in ("derive_passwords", "fetch_leaked_credentials")]
    with pytest.raises(ValueError, match="unreachable"):
        compile_scenario(spec(or_data))


def test_alternative_document_alone_satisfies_objective(or_data):
    or_data["actions"] = [a for a in or_data["actions"]
                          if a["id"] in ("fetch_leaked_credentials", "authenticate_callie")]
    program, env = deployed_program(or_data)
    report = execute_progression(program, env)
    assert report.success
    assert [a.action for a in report.actions] == ["fetch_leaked_credentials", "authenticate_callie"]


def test_either_credential_route_satisfies_objective_when_both_are_deployed(or_data):
    program, env = deployed_program(or_data)
    report = execute_progression(program, env)
    assert report.success
    assert report.objectives[0].evidence[0].action == "authenticate_callie"


def test_missing_discovery_clue_recovers_via_the_alternative_document(or_data):
    program, env = deployed_program(or_data, missing_clue="/policy")
    report = execute_progression(program, env)
    assert report.success
    assert any(a.action == "fetch_leaked_credentials" and a.passed for a in report.actions)
    assert all(a.action != "derive_passwords" for a in report.actions)


def test_late_alternative_credentials_recover_a_failed_authentication(or_data):
    """A corrupted policy rule yields a bad candidate that fails authentication
    first; the unrelated document route still has the real password and lets
    the actor retry and succeed, without ever retrying the fixed-input clue."""
    # Force the alternative document to be attempted after authentication has
    # already failed once, rather than racing ahead of the intended route.
    fetch = next(a for a in or_data["actions"] if a["id"] == "fetch_leaked_credentials")
    fetch["id"] = "zz_fetch_leaked_credentials"
    program, env = deployed_program(or_data)
    from goe.executor.runner import run

    def corrupt_rule_then_run(procedure, environment, context):
        result = run(procedure, environment, context)
        for step in result.steps:
            if "rule" in step.outputs:
                value = json.loads(step.outputs["rule"])
                value["parameters"]["suffix"] = "definitely_wrong"
                step.outputs["rule"] = json.dumps(value)
        return result

    report = execute_progression(program, env, corrupt_rule_then_run)
    assert report.success
    assert report.state.attempted_actions.count("authenticate_callie") == 2
    assert report.state.attempted_actions.count("read_policy") == 1
    ssh_outcomes = [a for a in report.actions if a.action == "authenticate_callie"]
    assert [a.passed for a in ssh_outcomes] == [False, True]
    assert any(a.action == "zz_fetch_leaked_credentials" and a.passed for a in report.actions)
    final = next(e for e in report.state.inventory if e.loot == "password_candidates")
    assert len(final.value) >= 2


def test_export_and_replay_the_alternative_route_package(tmp_path, or_data):
    path = tmp_path / "input.yaml"
    path.write_text(yaml.safe_dump(or_data))
    output = tmp_path / "package"
    report = run_scenario(path, output, env_factory=SimulatedEnvironment)
    assert report.success
    assert (output / "components/leaked_credentials/deploy.sh").exists()
    assert (output / "actions/fetch_leaked_credentials.yaml").exists()
    replay = replay_scenario(output, env_factory=SimulatedEnvironment)
    assert replay.success


def test_merged_credentials_keep_provenance_for_every_producer(or_data):
    next(a for a in or_data["actions"] if a["id"] == "fetch_leaked_credentials")["id"] = "zz_fetch_leaked_credentials"
    program, env = deployed_program(or_data)
    from goe.executor.runner import run

    def corrupt_rule(procedure, environment, context):
        result = run(procedure, environment, context)
        for step in result.steps:
            if "rule" in step.outputs:
                value = json.loads(step.outputs["rule"])
                value["parameters"]["suffix"] = "definitely_wrong"
                step.outputs["rule"] = json.dumps(value)
        return result

    report = execute_progression(program, env, corrupt_rule)
    assert report.success
    entry = next(e for e in report.state.inventory if e.loot == "password_candidates")
    assert entry.evidence.action == "derive_passwords"
    assert [c.action for c in entry.contributions] == ["derive_passwords", "zz_fetch_leaked_credentials"]
    assert all(c in report.state.acquisitions for c in entry.contributions)


def test_builder_values_never_enter_actor_projection_or_initial_state(or_data):
    scenario = spec(or_data)
    resolved = resolve_inputs(scenario, compile_scenario(scenario).build_plan).resolved_inputs
    password = resolved["account_password"]
    program = actor_program(scenario)
    assert password not in program.model_dump_json()
    assert program.initial_inventory == []
