"""Loot-model contract declared in an atom's ``loot:`` frontmatter block.

The contract says what a component built from the atom owns, which atom
variables it consumes, which loot an attacker can obtain from it, and what the
attacker needs first. It does not say how to build the component or how to
perform the acquisition: an LLM writes both from the atom's prose. The contract
is what code checks against, so it is strict and validated here.

This module only parses and validates contracts. Nothing in the scenario
compiler consumes them yet.
"""

from __future__ import annotations

import typing
from typing import Literal

from pydantic import Field, model_validator

from goe.scenario.models import LootSpec, Named, StrictModel, WorldObject

ObjectKind = Literal[typing.get_args(WorldObject.model_fields["kind"].annotation)]
LootKind = Literal[typing.get_args(LootSpec.model_fields["kind"].annotation)]
LootFormat = Literal[typing.get_args(LootSpec.model_fields["format"].annotation)]

# Format -> the loot kind it must be declared with. Mirrors the compiler's
# kind/format check so a contract cannot declare a combination the compiler
# would reject later.
FORMAT_KINDS = {"rule": "knowledge", "staff": "artifact", "credentials": "credential",
                "ssh_access": "capability", "root_execution": "capability"}


class LootPrerequisite(StrictModel):
    """Loot the attacker must already hold before attempting acquisition."""

    format: LootFormat
    # "system": any principal on the component's system will do.
    # "principal": a specific principal, chosen when the scenario is written.
    scope: Literal["system", "principal"] = "system"


class LootYield(Named):
    kind: LootKind
    # The scenario picks one of these per use, e.g. a leaked file can hold
    # free text or a credential pair.
    formats: list[LootFormat] = Field(min_length=1)
    source: str = Field(description="Owned resource role the loot comes from")
    scope: Literal["system", "principal"] = "system"
    requires: list[LootPrerequisite] = Field(default_factory=list)

    @model_validator(mode="after")
    def formats_match_kind(self):
        for fmt in self.formats:
            expected = FORMAT_KINDS.get(fmt)
            if expected is not None and expected != self.kind:
                raise ValueError(f"loot format {fmt} requires kind {expected}, not {self.kind}")
        if len(set(self.formats)) != len(self.formats):
            raise ValueError("duplicate loot formats")
        return self


class AtomLootContract(StrictModel):
    version: Literal[1]
    owns: dict[str, ObjectKind] = Field(min_length=1)
    consumes: list[str] = Field(default_factory=list)
    yields: list[LootYield] = Field(min_length=1)

    @model_validator(mode="after")
    def references(self):
        ids = [y.id for y in self.yields]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate yield ids")
        for item in self.yields:
            if item.source not in self.owns:
                raise ValueError(f"yield {item.id} source is not an owned role: {item.source}")
        if len(set(self.consumes)) != len(self.consumes):
            raise ValueError("duplicate consumed variables")
        return self


def _required_vars(frontmatter: dict) -> set[str]:
    # Entries are free text in places, e.g. "password (optional)".
    return {str(v).split()[0] for v in frontmatter.get("required_vars") or []}


def atom_loot_contract(atom_id: str) -> AtomLootContract | None:
    """The atom's validated contract, or None when it has no ``loot:`` block."""
    from goe.construction_crew.atoms import LOOT_METADATA_KEY, _frontmatter

    frontmatter = _frontmatter(atom_id)
    if LOOT_METADATA_KEY not in frontmatter:
        return None
    contract = AtomLootContract.model_validate(frontmatter[LOOT_METADATA_KEY])
    missing = set(contract.consumes) - _required_vars(frontmatter)
    if missing:
        raise ValueError(f"{atom_id}: consumed variables are not required_vars: {sorted(missing)}")
    return contract
