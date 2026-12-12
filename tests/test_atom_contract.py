"""Loot-model contracts declared in atom frontmatter. No models, no Docker."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from goe.construction_crew.atoms import load_atom, load_atom_for_prompt
from goe.scenario.atom_contract import AtomLootContract, atom_loot_contract

ATOMS = Path(__file__).parent.parent / "atoms"


def contract(**overrides):
    data = {"version": 1, "owns": {"file": "file"}, "consumes": ["file_path"],
            "yields": [{"id": "contents", "kind": "credential", "formats": ["credentials"],
                        "source": "file",
                        "requires": [{"format": "ssh_access", "scope": "system"}]}]}
    data.update(overrides)
    return data


def test_sensitive_file_declares_a_credential_leak_behind_a_foothold():
    result = atom_loot_contract("sensitive_file")
    assert result is not None
    assert result.owns == {"file": "file"}
    [leak] = result.yields
    assert (leak.kind, leak.formats, leak.source) == ("credential", ["credentials"], "file")
    assert [(r.format, r.scope) for r in leak.requires] == [("ssh_access", "system")]


def test_every_atom_contract_validates_and_atoms_without_one_return_none():
    declared = []
    for path in ATOMS.rglob("*.md"):
        result = atom_loot_contract(path.stem)
        if result is not None:
            declared.append(path.stem)
    assert "sensitive_file" in declared
    assert atom_loot_contract("xss_stored") is None  # not converted


def test_loot_block_is_hidden_from_builder_prompts():
    assert "loot:" in load_atom("sensitive_file")
    prompt = load_atom_for_prompt("sensitive_file")
    assert "loot:" not in prompt and "file_contents" not in prompt
    assert "required_vars: [file_path, file_content]" in prompt
    assert "### Logic Requirements:" in prompt


def test_valid_contract_parses():
    AtomLootContract.model_validate(contract())


@pytest.mark.parametrize("overrides, message", [
    ({"version": 2}, "version"),
    ({"owns": {}}, "owns"),
    ({"owns": {"file": "socket"}}, "owns"),
    ({"yields": []}, "yields"),
    ({"yields": [{"id": "x", "kind": "knowledge", "formats": ["credentials"], "source": "file"}]},
     "requires kind credential"),
    ({"yields": [{"id": "x", "kind": "credential", "formats": ["credentials"], "source": "dir"}]},
     "not an owned role"),
    ({"yields": [{"id": "x", "kind": "credential", "formats": ["telepathy"], "source": "file"}]},
     "formats"),
    ({"yields": [{"id": "x", "kind": "credential", "formats": ["credentials", "credentials"],
                  "source": "file"}]}, "duplicate loot formats"),
    ({"consumes": ["a", "a"]}, "duplicate consumed"),
    ({"extra": True}, "extra"),
])
def test_invalid_contracts_are_rejected(overrides, message):
    with pytest.raises(ValidationError, match=message):
        AtomLootContract.model_validate(contract(**overrides))


def test_consumed_variables_must_be_declared_required_vars(monkeypatch):
    import goe.construction_crew.atoms as atoms

    monkeypatch.setattr(atoms, "_frontmatter", lambda atom_id: {
        "id": atom_id, "required_vars": ["file_path"],
        "loot": contract(consumes=["file_path", "file_content"])})
    with pytest.raises(ValueError, match="neither required_vars nor contract inputs"):
        atom_loot_contract("fake")


def test_free_text_required_vars_still_match(monkeypatch):
    import goe.construction_crew.atoms as atoms

    monkeypatch.setattr(atoms, "_frontmatter", lambda atom_id: {
        "id": atom_id, "required_vars": ["file_path (optional)"],
        "loot": contract(consumes=["file_path"])})
    assert atom_loot_contract("fake") is not None


# -- pilot atoms: one per shape --

PILOT = {
    "sensitive_file": ("credential", ["credentials"], "system", None, [("ssh_access", "system", None)]),
    "redis_disable_auth": ("knowledge", ["text"], "system", None, []),
    "sqli_union": ("credential", ["credentials"], "system", None, []),
    "sudoers_no_passwd": ("capability", ["root_execution"], "principal", "root",
                          [("ssh_access", "principal", "username")]),
    "cron_job_hijack": ("capability", ["root_execution"], "principal", "root",
                        [("ssh_access", "principal", "username")]),
}


@pytest.mark.parametrize("atom_id", sorted(PILOT))
def test_pilot_contracts(atom_id):
    kind, formats, scope, principal, requires = PILOT[atom_id]
    [item] = atom_loot_contract(atom_id).yields
    assert (item.kind, item.formats, item.scope, item.principal) == (kind, formats, scope, principal)
    assert [(r.format, r.scope, r.principal_from) for r in item.requires] == requires


@pytest.mark.parametrize("atom_id", sorted(PILOT))
def test_pilot_prompts_and_existing_frontmatter_are_unchanged(atom_id):
    import yaml

    from goe.construction_crew.atoms import _frontmatter

    prompt = load_atom_for_prompt(atom_id)
    assert "loot:" not in prompt.split("---", 2)[1]
    stripped = yaml.safe_load(prompt.split("---", 2)[1])
    assert {k: v for k, v in _frontmatter(atom_id).items() if k != "loot"} == stripped


def root_yield(**overrides):
    item = {"id": "root", "kind": "capability", "formats": ["root_execution"], "source": "file",
            "scope": "principal", "principal": "root",
            "requires": [{"format": "ssh_access", "scope": "principal", "principal_from": "username"}]}
    item.update(overrides)
    return item


def test_principal_scoped_contract_parses():
    AtomLootContract.model_validate(contract(consumes=["username"], yields=[root_yield()]))


@pytest.mark.parametrize("overrides, message", [
    ({"principal": "callie"}, "scoped to principal root"),
    ({"scope": "system", "principal": None}, "scoped to principal root"),
    ({"principal": None}, "exactly one of principal, principal_from"),
    ({"principal_from": "username"}, "exactly one of principal, principal_from"),
    ({"principal": "Root!"}, "pattern"),
    ({"requires": [{"format": "ssh_access", "scope": "system", "principal_from": "username"}]},
     "cannot name a principal"),
    ({"requires": [{"format": "ssh_access", "scope": "principal", "principal_from": "operator"}]},
     "not a consumed variable"),
])
def test_invalid_principal_scoping_is_rejected(overrides, message):
    with pytest.raises(ValidationError, match=message):
        AtomLootContract.model_validate(contract(consumes=["username"], yields=[root_yield(**overrides)]))


def test_contract_inputs_let_web_atoms_consume_values_without_required_vars():
    result = atom_loot_contract("sqli_union")
    assert result.inputs == ["username", "password"]
    assert set(result.consumes) == {"username", "password"}


@pytest.mark.parametrize("overrides, message", [
    ({"inputs": ["other"]}, "inputs must also be consumed"),
    ({"consumes": ["a"], "inputs": ["a", "a"]}, "duplicate contract inputs"),
])
def test_invalid_contract_inputs(overrides, message):
    with pytest.raises(ValidationError, match=message):
        AtomLootContract.model_validate(contract(**overrides))


def test_contract_inputs_cannot_shadow_required_vars(monkeypatch):
    import goe.construction_crew.atoms as atoms

    monkeypatch.setattr(atoms, "_frontmatter", lambda atom_id: {
        "id": atom_id, "required_vars": ["file_path"],
        "loot": contract(consumes=["file_path"], inputs=["file_path"])})
    with pytest.raises(ValueError, match="duplicate required_vars"):
        atom_loot_contract("fake")


# -- every declared contract is usable in a scenario --

CONVERTED = sorted(p.stem for p in ATOMS.rglob("*.md") if atom_loot_contract(p.stem) is not None)


def test_expected_atoms_are_converted():
    assert len(CONVERTED) == 17
    assert {"sensitive_file", "sqli_union", "sudoers_no_passwd", "set_suid", "jwt_weak_secret"} <= set(CONVERTED)


def minimal_scenario(atom_id):
    """One system, one atom component, an action per yield, foothold given up front."""
    from goe.scenario.compiler import _is_web_atom

    contract = atom_loot_contract(atom_id)
    web = _is_web_atom(atom_id)
    objects = [{"id": f"{role}_obj", "kind": kind, "scope": {"system": "box"}}
               for role, kind in contract.owns.items()]
    allowed = {var: options[0] for y in contract.yields for var, options in y.when.items()}
    values = [{"id": f"v_{var}", "kind": "literal",
               "value": allowed.get(var, "callie" if var == "username" else "x")}
              for var in contract.consumes]
    component = {"id": "target", "template": "atom", "atom": atom_id, "system": "box",
                 "owns": {role: f"{role}_obj" for role in contract.owns},
                 "consumes": {var: f"v_{var}" for var in contract.consumes}}
    if web:
        component["runtime"] = "flask"
    loot = [{"id": "foothold", "kind": "capability", "identity": "ssh_access",
             "scope": {"system": "box", "principal": "callie"}, "format": "ssh_access"}]
    actions, objectives = [], []
    for item in contract.yields:
        principal = item.principal if item.scope == "principal" else None
        scope = {"system": "box", **({"principal": principal} if principal else {})}
        loot.append({"id": f"got_{item.id}", "kind": item.kind, "identity": item.id,
                     "scope": scope, "format": item.formats[0]})
        action = {"id": f"take_{item.id}",
                  "implementation": {"mechanism": "atom_acquire", "system": "box",
                                     "resource": f"{item.source}_obj", "atom_yield": item.id},
                  "rewards": [{"loot": f"got_{item.id}", "capture": "loot"}]}
        if item.requires:
            action["requires"] = {"loot": "foothold"}
        actions.append(action)
        objectives.append({"id": f"has_{item.id}", "requires": {"loot": f"got_{item.id}"}})
    return {"version": 1, "id": f"atom_{atom_id}",
            "systems": [{"id": "box", "os": "ubuntu", "services": [],
                         "network": {"hostname": "box", "exposed_ports": [5000, 22],
                                     "internal_ports": []}}],
            "objects": objects, "values": values, "components": [component], "loot": loot,
            "actions": actions,
            "initial_inventory": [{"loot": "foothold",
                                   "value": {"system": "box", "principal": "callie", "protocol": "ssh"}}],
            "objectives": objectives}


@pytest.mark.parametrize("atom_id", CONVERTED)
def test_every_converted_atom_compiles_in_a_minimal_scenario(atom_id):
    from goe.scenario.compiler import compile_scenario
    from goe.scenario.models import ScenarioSpec

    result = compile_scenario(ScenarioSpec.model_validate(minimal_scenario(atom_id)))
    assert all(f"got_{y.id}" in result.reachable_loot for y in atom_loot_contract(atom_id).yields)


# -- conditional yields --

def test_conditional_yields_are_declared():
    [sudo] = atom_loot_contract("sudoers_no_passwd").yields
    assert sudo.when == {"allowed_command": ["ALL"]}
    [cap] = atom_loot_contract("set_capability").yields
    assert cap.when == {"capability": ["cap_setuid+ep"]}


@pytest.mark.parametrize("when, message", [
    ({"username": []}, "at least one allowed value"),
    ({"not_consumed": ["x"]}, "must name consumed variables"),
])
def test_invalid_when_conditions(when, message):
    with pytest.raises(ValidationError, match=message):
        AtomLootContract.model_validate(contract(consumes=["username"], yields=[root_yield(when=when)]))
