"""Atom-backed scenario components, checked statically. No models, no Docker."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from goe.scenario.compiler import actor_program, compile_scenario
from goe.scenario.construction import build_components, resolve_inputs
from goe.scenario.models import ScenarioSpec

FIXTURE = Path(__file__).parent / "fixtures/scenarios/atom_sqli_ssh_sudo.yaml"


@pytest.fixture
def data():
    return yaml.safe_load(FIXTURE.read_text())


def by_id(items, item_id):
    return next(item for item in items if item["id"] == item_id)


def compile_data(data):
    return compile_scenario(ScenarioSpec.model_validate(data))


def test_atom_chain_compiles_and_reaches_root(data):
    result = compile_data(data)
    assert {"leaked_credentials", "callie_ssh_access", "office_root_execution"} <= set(result.reachable_loot)
    order = [t.component for t in result.build_plan.tasks]
    assert order.index("account") < order.index("sudo")
    assert "sudo: atom" in result.construction_mermaid
    assert "action: escalate_via_sudo" in result.progression_mermaid


def test_atom_components_cannot_be_built_until_the_llm_builder_is_wired(data):
    spec = ScenarioSpec.model_validate(data)
    plan = resolve_inputs(spec, compile_scenario(spec).build_plan)
    with pytest.raises(ValueError, match="needs the LLM builder"):
        build_components(spec, plan)


def test_actor_projection_holds_no_generated_password(data):
    spec = ScenarioSpec.model_validate(data)
    resolved = resolve_inputs(spec, compile_scenario(spec).build_plan).resolved_inputs
    assert resolved["account_password"] not in actor_program(spec).model_dump_json()


def test_atom_field_requires_atom_template(data):
    by_id(data["components"], "ssh")["atom"] = "sqli_union"
    with pytest.raises(ValidationError, match="only allowed with, template atom"):
        ScenarioSpec.model_validate(data)
    del by_id(data["components"], "ssh")["atom"]
    del by_id(data["components"], "shop")["atom"]
    with pytest.raises(ValidationError, match="atom is required"):
        ScenarioSpec.model_validate(data)


def test_atom_yield_requires_atom_acquire(data):
    by_id(data["actions"], "authenticate_callie")["implementation"]["atom_yield"] = "x"
    with pytest.raises(ValidationError, match="atom_yield is required for, and only allowed"):
        ScenarioSpec.model_validate(data)


@pytest.mark.parametrize("mutate, message", [
    # Component bindings follow the contract.
    (lambda d: by_id(d["components"], "shop").update(atom="set_suid"), "has no loot contract"),
    (lambda d: by_id(d["components"], "shop").update(atom="no_such_atom"), "has no loot contract"),
    (lambda d: by_id(d["components"], "shop").update(owns={"service": "web_app"}), "invalid resource/value bindings"),
    (lambda d: by_id(d["components"], "shop")["consumes"].pop("password"), "invalid resource/value bindings"),
    (lambda d: by_id(d["objects"], "sudo_rule").update(kind="document"), "resource kind/scope mismatch"),
    # Actions follow the contract's yields.
    (lambda d: by_id(d["actions"], "dump_users")["implementation"].update(atom_yield="nope"), "unknown atom yield"),
    (lambda d: by_id(d["actions"], "dump_users")["implementation"].update(resource="ssh_service"),
     "resource scope/template mismatch"),
    (lambda d: by_id(d["actions"], "escalate_via_sudo")["implementation"].update(atom_yield="leaked_credentials"),
     "unknown atom yield"),
    # Prerequisites must be guaranteed by the requirement.
    (lambda d: by_id(d["actions"], "escalate_via_sudo").update(requires={"loot": "leaked_credentials"}),
     "does not guarantee atom prerequisite ssh_access"),
    (lambda d: by_id(d["actions"], "escalate_via_sudo").pop("requires"),
     "does not guarantee atom prerequisite ssh_access"),
    # Rewards must match the yield's kind, format and principal.
    (lambda d: by_id(d["actions"], "dump_users").update(rewards=[{"loot": "callie_ssh_access", "capture": "loot"}]),
     "reward does not match atom yield"),
    (lambda d: by_id(d["actions"], "dump_users").update(rewards=[{"loot": "leaked_credentials", "capture": "stuff"}]),
     "reward does not match atom yield"),
])
def test_contract_violations_are_rejected(data, mutate, message):
    mutate(data)
    with pytest.raises(ValueError, match=message):
        compile_data(data)


def test_principal_from_binds_the_prerequisite_principal(data):
    # sudo for jamie needs SSH access as jamie; holding callie's access is not enough.
    data["values"].append({"id": "other_user", "kind": "literal", "value": "jamie"})
    by_id(data["components"], "sudo")["consumes"]["username"] = "other_user"
    with pytest.raises(ValueError, match="does not guarantee atom prerequisite ssh_access"):
        compile_data(data)


def test_principal_from_must_bind_a_literal(data):
    by_id(data["components"], "sudo")["consumes"]["username"] = "account_password"
    with pytest.raises(ValueError, match="principal_from must bind a literal principal"):
        compile_data(data)


def test_unguarded_root_reward_is_rejected(data):
    # The yield is scoped to root; a reward scoped to callie must not compile.
    data["loot"].append({"id": "fake_root", "kind": "capability", "identity": "fake_root",
                         "scope": {"system": "office", "principal": "callie"},
                         "format": "root_execution"})
    by_id(data["actions"], "escalate_via_sudo")["rewards"] = [{"loot": "fake_root", "capture": "loot"}]
    with pytest.raises(ValueError, match="root execution requires root principal scope"):
        compile_data(data)
