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
    assert atom_loot_contract("redis_disable_auth") is None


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
    with pytest.raises(ValueError, match="not required_vars"):
        atom_loot_contract("fake")


def test_free_text_required_vars_still_match(monkeypatch):
    import goe.construction_crew.atoms as atoms

    monkeypatch.setattr(atoms, "_frontmatter", lambda atom_id: {
        "id": atom_id, "required_vars": ["file_path (optional)"],
        "loot": contract(consumes=["file_path"])})
    assert atom_loot_contract("fake") is not None
