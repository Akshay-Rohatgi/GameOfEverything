"""Version 1 construction, progression, and execution contracts."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from goe.models.artifacts import BuildArtifact
from goe.models.procedure import Procedure
from goe.models.system import System


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Named(StrictModel):
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]*$")


class Scope(StrictModel):
    system: str | None = None
    principal: str | None = Field(default=None, pattern=r"^[a-z_][a-z0-9_-]*$")

    @model_validator(mode="after")
    def principal_has_system(self):
        if self.principal is not None and self.system is None:
            raise ValueError("principal scope requires a system")
        return self


# Public, fixed paths for the one writable-cron component allowed per system.
# They carry no construction values, so the actor program may project them.
CRON_SCRIPT_PATH = "/usr/local/bin/goe-maintenance.sh"
CRON_JOB_PATH = "/etc/cron.d/goe-maintenance"
ROOT_PROOF_DIRECTORY = "/var/lib/goe-root-proof"
ROOT_PROOF_PATH = f"{ROOT_PROOF_DIRECTORY}/proof"


class WorldObject(Named):
    kind: Literal["document", "directory", "account", "service", "file", "job"]
    scope: Scope


class LiteralValue(Named):
    kind: Literal["literal"]
    value: JsonValue


class GeneratedValue(Named):
    kind: Literal["generated"]
    length: int = Field(default=16, ge=8, le=128)


class DerivedValue(Named):
    kind: Literal["derived"]
    transform: str
    inputs: dict[str, str]


SharedValue = Annotated[LiteralValue | GeneratedValue | DerivedValue, Field(discriminator="kind")]


class ComponentSpec(Named):
    template: str
    system: str
    owns: dict[str, str]
    consumes: dict[str, str] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    port: int = Field(default=5000, ge=1, le=65535)
    # With template "atom": the atom whose loot contract defines this
    # component's owned roles and consumed variables.
    atom: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]*$")
    # With template "atom": the runtime the LLM builder targets. "system" for
    # OS-level atoms; a web runtime for web-vulnerability atoms.
    runtime: Literal["system", "flask", "express", "apache_php"] | None = None

    @model_validator(mode="after")
    def atom_only_for_atom_template(self):
        if (self.template == "atom") != (self.atom is not None):
            raise ValueError("atom is required for, and only allowed with, template atom")
        if self.runtime is not None and self.template != "atom":
            raise ValueError("runtime is only allowed with template atom")
        return self

    @property
    def atom_runtime(self) -> str:
        return self.runtime or "system"


class LootSpec(Named):
    kind: Literal["knowledge", "artifact", "credential", "capability"]
    identity: str = Field(min_length=1)
    scope: Scope = Field(default_factory=Scope)
    format: Literal["text", "rule", "staff", "credentials", "ssh_access", "root_execution"]

    @property
    def key(self) -> tuple[str, str, str | None, str | None]:
        """Producer-independent identity: equivalent loot satisfies the same need."""
        return self.kind, self.identity, self.scope.system, self.scope.principal


class Requirement(StrictModel):
    loot: str | None = None
    all: list[Requirement] | None = None
    any: list[Requirement] | None = None

    @model_validator(mode="after")
    def one_operator(self):
        if sum(v is not None for v in (self.loot, self.all, self.any)) != 1:
            raise ValueError("requirement needs exactly one of loot, all, any")
        if self.any == []:
            raise ValueError("OR requirement cannot be empty")
        return self

    def leaves(self) -> list[str]:
        if self.loot is not None:
            return [self.loot]
        return [leaf for child in (self.all if self.all is not None else self.any)
                for leaf in child.leaves()]


class Implementation(StrictModel):
    mechanism: str
    system: str
    resource: str | None = None
    inputs: dict[str, str] = Field(default_factory=dict)
    principal: str | None = Field(default=None, pattern=r"^[a-z_][a-z0-9_-]*$")
    # With mechanism "atom_acquire": the yield id in the owning atom's contract.
    atom_yield: str | None = None

    @model_validator(mode="after")
    def atom_yield_only_for_atom_acquire(self):
        if (self.mechanism == "atom_acquire") != (self.atom_yield is not None):
            raise ValueError("atom_yield is required for, and only allowed with, atom_acquire")
        return self


class RewardSpec(StrictModel):
    loot: str
    capture: str


class ActionSpec(Named):
    requires: Requirement = Field(default_factory=lambda: Requirement(all=[]))
    implementation: Implementation
    rewards: list[RewardSpec] = Field(min_length=1)


class InitialLoot(StrictModel):
    loot: str
    value: JsonValue


class ObjectiveSpec(Named):
    requires: Requirement
    required: bool = True

    @field_validator("requires")
    @classmethod
    def nonempty(cls, value):
        if not value.leaves():
            raise ValueError("objective must require loot")
        return value


class ScenarioSpec(Named):
    version: Literal[1]
    systems: list[System] = Field(min_length=1)
    objects: list[WorldObject]
    values: list[SharedValue]
    components: list[ComponentSpec]
    loot: list[LootSpec]
    actions: list[ActionSpec]
    initial_inventory: list[InitialLoot] = Field(default_factory=list)
    objectives: list[ObjectiveSpec] = Field(min_length=1)

    @field_validator("systems", mode="before")
    @classmethod
    def strict_system_fields(cls, systems):
        # Reuse the legacy System model while keeping this format closed to
        # misspelled keys that the legacy model would silently discard.
        if isinstance(systems, list):
            for system in systems:
                if not isinstance(system, dict):
                    continue
                if set(system) - {"id", "os", "services", "network"}:
                    raise ValueError("unknown scenario system fields")
                network = system.get("network")
                if isinstance(network, dict) and set(network) - {"hostname", "exposed_ports", "internal_ports"}:
                    raise ValueError("unknown scenario network fields")
        return systems

    def system_by_id(self, system_id: str) -> System | None:
        return next((s for s in self.systems if s.id == system_id), None)


class ConstructionTask(StrictModel):
    component: str
    dependencies: list[str]


class BuildPlan(StrictModel):
    value_order: list[str]
    tasks: list[ConstructionTask]
    resolved_inputs: dict[str, JsonValue] = Field(default_factory=dict)


class CompiledScenario(StrictModel):
    build_plan: BuildPlan
    construction_mermaid: str
    progression_mermaid: str
    reachable_loot: list[str]


class ComponentArtifact(StrictModel):
    component: str
    system: str
    artifact: BuildArtifact
    deploy_script: str
    readiness_command: str


class ActorSystem(StrictModel):
    id: str
    host: str
    ports: list[int]


class ActorProgram(StrictModel):
    """The actor-facing projection deliberately has no components/shared values."""

    systems: list[ActorSystem]
    endpoints: dict[str, str]
    # Public filesystem paths by resource id (e.g. a cron script and its proof
    # location). Defaulted so version-1 programs recorded before this field
    # existed still validate.
    public_resources: dict[str, dict[str, str]] = Field(default_factory=dict)
    loot: list[LootSpec]
    actions: list[ActionSpec]
    initial_inventory: list[InitialLoot]
    objectives: list[ObjectiveSpec]


class Acquisition(StrictModel):
    action: str
    outputs: dict[str, JsonValue]
    procedure: Procedure | None = None


class AcquiredLoot(StrictModel):
    loot: str
    value: JsonValue
    evidence: Acquisition | None = None
    # Every successful producer that contributed to merged credential loot, in
    # order. `evidence` stays the first producer; this keeps later ones too.
    contributions: list[Acquisition] = Field(default_factory=list)


class ActorState(StrictModel):
    inventory: list[AcquiredLoot] = Field(default_factory=list)
    acquisitions: list[Acquisition] = Field(default_factory=list)
    attempted_actions: list[str] = Field(default_factory=list)
    succeeded_actions: list[str] = Field(default_factory=list)
    # Signatures of the bound inputs an action was tried with. An action whose
    # bound inputs never change after a failure is tried at most once; new
    # acquired values (e.g. merged credentials) produce a new signature and
    # unlock another attempt.
    attempted_signatures: dict[str, list[str]] = Field(default_factory=dict)
    # Passwords that failed SSH login, by "<system>/<principal>". A retry skips
    # them, so merged credentials don't repeat a login already known to fail.
    failed_logins: dict[str, list[str]] = Field(default_factory=dict)


class ActorContext(StrictModel):
    systems: list[ActorSystem]
    endpoints: dict[str, str]
    public_resources: dict[str, dict[str, str]] = Field(default_factory=dict)
    initial_inventory: list[InitialLoot]
    inventory: list[AcquiredLoot]
    failed_logins: dict[str, list[str]] = Field(default_factory=dict)


class ActionOutcome(StrictModel):
    action: str
    passed: bool
    reason: str
    outputs: dict[str, JsonValue] = Field(default_factory=dict)
    procedure: Procedure | None = None
    # Passwords this attempt tried that did not verify the principal.
    failed_logins: list[str] = Field(default_factory=list)
    # Every login procedure run in this attempt, in order. `procedure` is the
    # last of them, kept for compatibility with earlier reports.
    tried_procedures: list[Procedure] = Field(default_factory=list)


class ObjectiveOutcome(StrictModel):
    objective: str
    required: bool
    met: bool
    evidence: list[Acquisition] = Field(default_factory=list)


class DeploymentOutcome(StrictModel):
    component: str
    passed: bool
    stdout: str = ""
    stderr: str = ""


class ExecutionReport(StrictModel):
    success: bool
    state: ActorState
    actions: list[ActionOutcome]
    objectives: list[ObjectiveOutcome]
    deployment: list[DeploymentOutcome] = Field(default_factory=list)
    error: str | None = None
