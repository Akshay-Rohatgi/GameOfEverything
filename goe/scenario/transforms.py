"""Registered data-only transforms shared by builders and local actor actions."""

from __future__ import annotations

import string

from pydantic import Field, TypeAdapter, model_validator

from goe.scenario.models import LootSpec, StrictModel


class PasswordRule(StrictModel):
    format: str = Field(min_length=1, max_length=256)
    parameters: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def restricted_format(self):
        # Plain named fields only: no attribute traversal, indexing, conversion,
        # format specifications, eval, or executable expressions.
        fields = []
        for _, name, spec, conversion in string.Formatter().parse(self.format):
            if name is not None:
                if not name.isidentifier() or spec or conversion:
                    raise ValueError("password format accepts only plain named fields")
                fields.append(name)
        if not fields:
            raise ValueError("password format must contain a named field")
        return self


class StaffRecord(StrictModel):
    username: str = Field(pattern=r"^[a-z_][a-z0-9_-]*$")
    attributes: dict[str, str]


class Credential(StrictModel):
    username: str = Field(pattern=r"^[a-z_][a-z0-9_-]*$")
    password: str = Field(min_length=1, max_length=512)

    @model_validator(mode="after")
    def password_line(self):
        if any(c in self.password for c in "\x00\r\n"):
            raise ValueError("password cannot contain NUL or line breaks")
        return self


class SSHAccess(StrictModel):
    system: str
    principal: str
    protocol: str = "ssh"


class RootExecution(StrictModel):
    """Evidence that an actor-chosen nonce was produced by UID 0.

    The nonce is generated fresh by the actor on every run, so a proof file
    left over from an earlier container or attempt cannot satisfy this.
    """

    system: str
    principal: str = "root"
    uid: int = 0
    nonce: str = Field(pattern=r"^[0-9a-f]{32}$")
    proof_path: str


def parse_root_proof(output: str, nonce: str, system: str, proof_path: str) -> dict:
    """Validate proof text collected over SSH; raise ValueError if it is not
    fresh root evidence.

    ``output`` is, in order: the proof file's nonce line and UID line,
    ``stat -c '%u %a'`` of the proof file, the same for its parent directory,
    and whether the SSH principal can write that directory. A printed "root"
    string proves nothing: the nonce must match this attempt, the job must
    have run as UID 0, and both file and parent must be root-owned with the
    parent unwritable by the principal.
    """
    lines = output.strip().splitlines()
    if len(lines) != 5:
        raise ValueError("proof output has an unexpected shape")
    proof_nonce, uid, file_stat, parent_stat, parent_writable = (line.strip() for line in lines)
    if proof_nonce != nonce:
        raise ValueError("proof nonce does not match this attempt (stale or forged proof)")
    if uid != "0":
        raise ValueError(f"proof was not produced by UID 0 (got {uid!r})")
    for label, value in (("proof file", file_stat), ("proof directory", parent_stat)):
        owner, _, mode = value.partition(" ")
        if owner != "0":
            raise ValueError(f"{label} is not root-owned")
        if not mode.isdigit() or int(mode, 8) & 0o022:
            raise ValueError(f"{label} is writable by group or other")
    if parent_writable != "parent_writable=no":
        raise ValueError("proof directory is writable by the SSH principal")
    return RootExecution(system=system, nonce=nonce, proof_path=proof_path).model_dump()


def parse_staff(value) -> list[StaffRecord]:
    records = TypeAdapter(list[StaffRecord]).validate_python(value, strict=True)
    if not records or len({r.username for r in records}) != len(records):
        raise ValueError("staff directory must contain unique usernames")
    return records


def format_passwords(rule_value, staff_value) -> list[dict]:
    rule = PasswordRule.model_validate(rule_value)
    records = parse_staff(staff_value)
    credentials = []
    for record in records:
        if set(record.attributes) & (set(rule.parameters) | {"username"}):
            raise ValueError("staff attributes overlap password parameters")
        fields = {**record.attributes, **rule.parameters, "username": record.username}
        password = rule.format.format_map(fields)
        credentials.append(Credential(username=record.username, password=password).model_dump())
    return credentials


def string_format(inputs: dict) -> str:
    if set(inputs) != {"rule", "staff", "username"} or not isinstance(inputs["username"], str):
        raise ValueError("string_format needs rule, staff, and username inputs")
    matches = [c for c in format_passwords(inputs["rule"], inputs["staff"])
               if c["username"] == inputs["username"]]
    if len(matches) != 1:
        raise ValueError("account username is absent from staff directory")
    return matches[0]["password"]


DERIVATIONS = {"string_format": string_format}


def validate_loot_value(loot: LootSpec, value):
    """Validate real output shapes before admitting anything to inventory."""
    if loot.format == "rule":
        return PasswordRule.model_validate(value).model_dump()
    if loot.format == "staff":
        return [r.model_dump() for r in parse_staff(value)]
    if loot.format == "credentials":
        credentials = TypeAdapter(list[Credential]).validate_python(value, strict=True)
        if not credentials or len({c.username for c in credentials}) != len(credentials):
            raise ValueError("credential candidates must contain unique usernames")
        if loot.scope.principal and any(c.username != loot.scope.principal for c in credentials):
            raise ValueError("credentials do not match principal scope")
        return [c.model_dump() for c in credentials]
    if loot.format == "ssh_access":
        access = SSHAccess.model_validate(value)
        if (access.protocol != "ssh" or access.system != loot.scope.system
                or access.principal != loot.scope.principal):
            raise ValueError("SSH access does not match loot scope")
        return access.model_dump()
    if loot.format == "root_execution":
        proof = RootExecution.model_validate(value)
        if (proof.principal != "root" or proof.uid != 0
                or proof.system != loot.scope.system
                or loot.scope.principal != "root"):
            raise ValueError("root execution does not match loot scope")
        return proof.model_dump()
    if not isinstance(value, str):
        raise ValueError("text loot requires a string")
    return value
