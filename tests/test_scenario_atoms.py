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


class FakeBuilder:
    """Stands in for the LLM crew: records calls, returns a fixed artifact."""

    def __init__(self, port=5000):
        self.calls = []
        self.port = port

    def __call__(self, spec, component, inputs):
        from goe.models.artifacts import BuildArtifact

        self.calls.append((component.id, component.atom, dict(inputs)))
        if component.atom_runtime == "system":
            return BuildArtifact(source_files={"setup.sh": f"#!/bin/bash\necho {component.id}\n"},
                                 primary_source="setup.sh", app_dir=f"/opt/{component.id}")
        return BuildArtifact(source_files={"app.py": "print('app')\n"}, primary_source="app.py",
                             port=self.port, app_dir=f"/opt/{component.id}")


def test_export_builds_atom_components_once_and_replay_reuses_them(data, tmp_path):
    from unittest.mock import patch

    from goe.scenario.package import export_package, load_package

    spec = ScenarioSpec.model_validate(data)
    builder = FakeBuilder()
    with patch("goe.bedrock.call", side_effect=AssertionError("model call")):
        output, components = export_package(spec, tmp_path / "pkg", atom_builder=builder)
        assert sorted(c[0] for c in builder.calls) == ["shop", "sudo"]
        shop_inputs = next(c[2] for c in builder.calls if c[0] == "shop")
        assert set(shop_inputs) == {"username", "password"}
        assert shop_inputs["username"] == "callie" and len(shop_inputs["password"]) == 16
        by_component = {c.component: c for c in components}
        assert by_component["sudo"].deploy_script == "#!/bin/bash\necho sudo\n"
        assert "app.py" in by_component["shop"].deploy_script  # rendered by the flask runtime
        assert by_component["shop"].readiness_command == "nc -z localhost 5000"
        assert (output / "components/shop/deploy.sh").exists()
        action = yaml.safe_load((output / "actions/dump_users.yaml").read_text())
        assert action == {"atom_acquire": "leaked_credentials", "resource": "web_app", "procedure": None}

        # Replay reads the recorded artifacts; the builder is never called again.
        calls = len(builder.calls)
        _, replayed = load_package(output)
        assert len(builder.calls) == calls
        assert {c.component: c.deploy_script for c in replayed} == {
            c.component: c.deploy_script for c in components}


def test_built_artifact_must_serve_the_declared_port(data, tmp_path):
    from goe.scenario.package import export_package

    with pytest.raises(ValueError, match="serves port 8080, scenario declares 5000"):
        export_package(ScenarioSpec.model_validate(data), tmp_path / "pkg",
                       atom_builder=FakeBuilder(port=8080))


def test_default_builder_runs_architect_and_developer_but_not_the_attacker(data, monkeypatch):
    from goe.construction_crew import architect, attacker, developer
    from goe.models.artifacts import BuildArtifact
    from goe.scenario.atom_builder import build_with_crew

    seen = {}
    monkeypatch.setattr(architect, "plan", lambda entity, edges, system_context=None:
                        seen.setdefault("plan", (entity, system_context)) and "PLAN")
    def develop(entity, plan, edges, system_context=None, **kwargs):
        seen["develop"] = (entity, plan)
        return BuildArtifact(source_files={"app.py": ""}, primary_source="app.py", port=5000), {}
    monkeypatch.setattr(developer, "develop", develop)
    monkeypatch.setattr(attacker, "attack", lambda *a, **k: pytest.fail("attacker must not run"))

    spec = ScenarioSpec.model_validate(data)
    shop = next(c for c in spec.components if c.id == "shop")
    artifact = build_with_crew(spec, shop, {"username": "callie", "password": "p4ss"})
    assert artifact.port == 5000
    entity, context = seen["plan"]
    assert entity.atoms == ["sqli_union"] and entity.runtime.value == "flask"
    assert entity.config == {"password": "p4ss", "username": "callie"}
    assert "`shop`, built from atom `sqli_union`" in context
    assert seen["develop"][1] == "PLAN"


@pytest.mark.parametrize("mutate, message", [
    (lambda d: by_id(d["components"], "shop").update(runtime="system"), "needs a web runtime"),
    (lambda d: by_id(d["components"], "sudo").update(runtime="flask"), "needs a system runtime"),
    (lambda d: by_id(d["components"], "shop").update(runtime="express"), "express components serve on port 3000"),
    (lambda d: (by_id(d["components"], "shop").update(runtime="express", port=3000)),
     "port must be declared on its system"),
])
def test_atom_runtime_and_port_are_checked(data, mutate, message):
    mutate(data)
    with pytest.raises(ValueError, match=message):
        compile_data(data)


def test_runtime_requires_atom_template(data):
    by_id(data["components"], "ssh")["runtime"] = "flask"
    with pytest.raises(ValidationError, match="runtime is only allowed with template atom"):
        ScenarioSpec.model_validate(data)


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
    (lambda d: by_id(d["components"], "shop").update(atom="xss_stored"), "has no loot contract"),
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


# -- atoms that need a platform service recipe --

REDIS_SCENARIO = {
    "version": 1, "id": "atom_redis",
    "systems": [{"id": "cache", "os": "ubuntu", "services": [],
                 "network": {"hostname": "cache", "exposed_ports": [6379], "internal_ports": []}}],
    "objects": [{"id": "redis_service", "kind": "service", "scope": {"system": "cache"}}],
    "values": [],
    "components": [{"id": "cache_db", "template": "atom", "atom": "redis_disable_auth",
                    "system": "cache", "owns": {"service": "redis_service"}}],
    "loot": [{"id": "cached_data", "kind": "knowledge", "identity": "cache_data",
              "scope": {"system": "cache"}, "format": "text"}],
    "actions": [{"id": "read_cache",
                 "implementation": {"mechanism": "atom_acquire", "system": "cache",
                                    "resource": "redis_service", "atom_yield": "stored_data"},
                 "rewards": [{"loot": "cached_data", "capture": "loot"}]}],
    "objectives": [{"id": "read_cached_data", "requires": {"loot": "cached_data"}}],
}


def test_service_recipe_is_installed_before_the_atom_component(tmp_path):
    import copy
    import re

    from goe.scenario.package import export_package

    spec = ScenarioSpec.model_validate(copy.deepcopy(REDIS_SCENARIO))
    _, [component] = export_package(spec, tmp_path / "pkg", atom_builder=FakeBuilder())
    script = component.deploy_script
    runs = re.findall(r"^bash (\S+)$", script, re.MULTILINE)
    assert runs == ["/opt/goe-scenario/cache_db/services.sh", "/opt/goe-scenario/cache_db/component.sh"]
    import base64
    encoded = {dest: data for data, dest in
               re.findall(r"printf '%s' '([^']+)' \| base64 -d > (\S+)", script)}
    services = base64.b64decode(encoded["/opt/goe-scenario/cache_db/services.sh"]).decode()
    assert "redis-server" in services
    assert base64.b64decode(encoded["/opt/goe-scenario/cache_db/component.sh"]).decode() == \
        "#!/bin/bash\necho cache_db\n"


def test_builder_is_told_which_services_the_platform_provides():
    from goe.scenario.atom_builder import system_context

    spec = ScenarioSpec.model_validate(REDIS_SCENARIO)
    context = system_context(spec, spec.components[0], {})
    assert "before this component: `redis`. Do not install or start them." in context


def test_atoms_without_services_deploy_their_script_directly(data, tmp_path):
    from goe.scenario.package import export_package

    _, components = export_package(ScenarioSpec.model_validate(data), tmp_path / "pkg",
                                   atom_builder=FakeBuilder())
    sudo = next(c for c in components if c.component == "sudo")
    assert "services.sh" not in sudo.deploy_script


# -- conditional yields --

def test_sudo_yield_requires_an_unrestricted_command(data):
    by_id(data["values"], "sudo_command")["value"] = "/usr/bin/id"
    with pytest.raises(ValueError, match=r"needs allowed_command to be a literal in \['ALL'\]"):
        compile_data(data)


def test_sudo_yield_rejects_values_it_cannot_check(data):
    by_id(data["components"], "sudo")["consumes"]["allowed_command"] = "account_password"
    with pytest.raises(ValueError, match="needs allowed_command to be a literal"):
        compile_data(data)
