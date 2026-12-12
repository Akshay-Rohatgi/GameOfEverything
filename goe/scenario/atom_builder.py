"""Build atom-backed scenario components with the LLM construction crew.

Only the builder half of the crew runs here: the Architect plans and the
Developer writes the component from the atom. The Attacker agent is not used;
acquisition procedures for ``atom_acquire`` actions are separate work.

Components are built once, when a package is exported. The package records the
artifact and deploy script, so replay deploys the recorded component and makes
no model calls.
"""

from __future__ import annotations

import base64
import json
import shlex

from goe.models.artifacts import BuildArtifact
from goe.scenario.models import ComponentArtifact, ComponentSpec, ScenarioSpec


def _config_value(value) -> str:
    # Entity.config is strictly str -> str; structured values travel as JSON.
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


def atom_entity(spec: ScenarioSpec, component: ComponentSpec, inputs: dict):
    """The construction-crew entity for one atom-backed component.

    The atom's consumed variables become the entity's planner-pinned config, so
    the Developer embeds exactly the scenario's values (for example the account
    credentials a web app stores, so a leak matches a real login).
    """
    from goe.construction_crew.atoms import _frontmatter
    from goe.models.entity import Entity

    description = _frontmatter(component.atom).get("description", component.atom)
    return Entity(
        id=component.id, description=str(description), system_id=component.system,
        runtime=component.atom_runtime, requires=[], provides=[],
        atoms=[component.atom],
        config={var: _config_value(inputs[var]) for var in sorted(inputs)},
    )


def required_services(component: ComponentSpec, inputs: dict) -> list[str]:
    """Platform service recipes the atom needs (``requires_service[_by]``)."""
    from goe.construction_crew.atoms import resolve_required_services

    config = {var: _config_value(value) for var, value in inputs.items()}
    return resolve_required_services(component.atom, config)


def system_context(spec: ScenarioSpec, component: ComponentSpec, inputs: dict | None = None) -> str:
    system = spec.system_by_id(component.system)
    others = [c.id for c in spec.components if c.system == component.system and c.id != component.id]
    services = required_services(component, inputs or {})
    return (
        "## Scenario System\n\n"
        f"- System: `{system.id}` (hostname `{system.network.hostname}`, OS {system.os})\n"
        f"- This component: `{component.id}`, built from atom `{component.atom}`\n"
        f"- Other components on this system, built separately: "
        f"{', '.join(f'`{c}`' for c in others) or 'none'}\n"
        f"- Services the platform installs and starts before this component: "
        f"{', '.join(f'`{svc}`' for svc in services) or 'none'}. Do not install or start them.\n"
        "- Build only this component. Use the pinned config values exactly.\n"
    )


def build_with_crew(spec: ScenarioSpec, component: ComponentSpec, inputs: dict) -> BuildArtifact:
    """Architect -> Developer for one atom component. Makes model calls."""
    from goe.construction_crew import architect, developer

    entity = atom_entity(spec, component, inputs)
    context = system_context(spec, component, inputs)
    plan = architect.plan(entity, {}, system_context=context)
    artifact, _outgoing = developer.develop(entity, plan, {}, system_context=context)
    return artifact


def _sequence(component: ComponentSpec, scripts: list[tuple[str, str]]) -> str:
    """One deploy script that writes each step to disk and runs them in order."""
    directory = f"/opt/goe-scenario/{component.id}"
    lines = ["#!/bin/bash", "set -euo pipefail", f"install -d -m 700 {shlex.quote(directory)}"]
    for name, content in scripts:
        dest = shlex.quote(f"{directory}/{name}")
        encoded = base64.b64encode(content.encode()).decode()
        lines += [f"printf '%s' '{encoded}' | base64 -d > {dest}", f"chmod 700 {dest}",
                  f"bash {dest}"]
    return "\n".join(lines) + "\n"


def component_artifact(spec: ScenarioSpec, component: ComponentSpec,
                       artifact: BuildArtifact, inputs: dict | None = None) -> ComponentArtifact:
    """Deploy script and readiness check for a built atom component.

    Service recipes the atom requires run first, rendered for the system's
    distro, then the component itself.
    """
    runtime = component.atom_runtime
    if runtime == "system":
        if artifact.primary_source not in artifact.source_files:
            raise ValueError(f"{component.id}: primary source is missing from the artifact")
        script = artifact.source_files[artifact.primary_source]
        # A system atom's effect is checked by the acquisition, not here; this
        # only confirms the setup script ran without failing.
        readiness = "true"
    else:
        from goe.runtimes.registry import get_registry

        if artifact.port != component.port:
            raise ValueError(f"{component.id}: built artifact serves port {artifact.port}, "
                             f"scenario declares {component.port}")
        script = get_registry().deploy(runtime, artifact)
        readiness = f"nc -z localhost {shlex.quote(str(component.port))}"
    services = required_services(component, inputs or {})
    if services:
        from goe.distros import get_profile
        from goe.models.system import ServiceSpec
        from goe.services.registry import get_registry as service_registry

        profile = get_profile(spec.system_by_id(component.system).os)
        service_script = service_registry().deploy_all(
            [ServiceSpec(id=svc) for svc in services], profile=profile)
        script = _sequence(component, [("services.sh", service_script), ("component.sh", script)])
    return ComponentArtifact(component=component.id, system=component.system,
                             artifact=artifact, deploy_script=script,
                             readiness_command=readiness)
