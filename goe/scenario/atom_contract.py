"""Loot-model contract declared in an atom's ``loot:`` frontmatter block.

The contract says what a component built from the atom owns, which atom
variables it consumes, which loot an attacker can obtain from it, and what the
attacker needs first. It does not say how to build the component or how to
perform the acquisition: an LLM writes both from the atom's prose. The contract
is what code checks against, so it is strict and validated here.

This module parses and validates contracts.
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


PRINCIPAL_PATTERN = r"^[a-z_][a-z0-9_-]*$"


class _Scoped(StrictModel):
    # "system": not tied to one principal on the component's system.
    # "principal": tied to one principal, named either literally (`principal`,
    # e.g. root) or by a consumed atom variable (`principal_from`, e.g.
    # username), so the scenario binds it when the atom is used.
    scope: Literal["system", "principal"] = "system"
    principal: str | None = Field(default=None, pattern=PRINCIPAL_PATTERN)
    principal_from: str | None = None

    @model_validator(mode="after")
    def principal_matches_scope(self):
        named = sum(v is not None for v in (self.principal, self.principal_from))
        if self.scope == "system" and named:
            raise ValueError("system-scoped loot cannot name a principal")
        if self.scope == "principal" and named != 1:
            raise ValueError("principal-scoped loot needs exactly one of principal, principal_from")
        return self


class LootPrerequisite(_Scoped):
    """Loot the attacker must already hold before attempting acquisition."""

    format: LootFormat


class LootYield(Named, _Scoped):
    kind: LootKind
    # The scenario picks one of these per use, e.g. a leaked file can hold
    # free text or a credential pair.
    formats: list[LootFormat] = Field(min_length=1)
    source: str = Field(description="Owned resource role the loot comes from")
    requires: list[LootPrerequisite] = Field(default_factory=list)
    # Consumed variable -> the literal values for which this yield is real.
    # Example: sudo only reaches root when allowed_command is ALL. A scenario
    # binding any other value, or a non-literal value, cannot claim the yield.
    when: dict[str, list[str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def formats_match_kind(self):
        for fmt in self.formats:
            expected = FORMAT_KINDS.get(fmt)
            if expected is not None and expected != self.kind:
                raise ValueError(f"loot format {fmt} requires kind {expected}, not {self.kind}")
        if len(set(self.formats)) != len(self.formats):
            raise ValueError("duplicate loot formats")
        # Same rule as the compiler: root execution is scoped to root.
        if "root_execution" in self.formats and self.principal != "root":
            raise ValueError("root_execution loot must be scoped to principal root")
        if any(not values for values in self.when.values()):
            raise ValueError("when conditions need at least one allowed value")
        return self


class AtomLootContract(StrictModel):
    version: Literal[1]
    owns: dict[str, ObjectKind] = Field(min_length=1)
    consumes: list[str] = Field(default_factory=list)
    # Variables only the loot model uses, so they are not atom required_vars
    # (which the existing planner pins). Each must also be listed in consumes.
    # Example: the credentials a web atom stores, so a leak matches an account.
    inputs: list[str] = Field(default_factory=list)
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
        if len(set(self.inputs)) != len(self.inputs):
            raise ValueError("duplicate contract inputs")
        if set(self.inputs) - set(self.consumes):
            raise ValueError("contract inputs must also be consumed")
        for item in self.yields:
            if set(item.when) - set(self.consumes):
                raise ValueError(f"when conditions must name consumed variables: {item.id}")
            for scoped in (item, *item.requires):
                if scoped.principal_from is not None and scoped.principal_from not in self.consumes:
                    raise ValueError(f"principal_from is not a consumed variable: "
                                     f"{scoped.principal_from}")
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
    required = _required_vars(frontmatter)
    missing = set(contract.consumes) - required - set(contract.inputs)
    if missing:
        raise ValueError(f"{atom_id}: consumed variables are neither required_vars nor "
                         f"contract inputs: {sorted(missing)}")
    clashing = set(contract.inputs) & required
    if clashing:
        raise ValueError(f"{atom_id}: contract inputs duplicate required_vars: {sorted(clashing)}")
    return contract
