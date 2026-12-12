"""Validate definitions and derive construction/progression graphs without side effects."""

from __future__ import annotations

from pathlib import Path

import yaml

from goe.scenario.models import (
    CRON_SCRIPT_PATH, ROOT_PROOF_DIRECTORY, ROOT_PROOF_PATH, ActorProgram, ActorSystem,
    BuildPlan, CompiledScenario, ConstructionTask, DerivedValue, GeneratedValue, LiteralValue,
    Requirement,
    ScenarioSpec,
)
from goe.scenario.transforms import DERIVATIONS, PasswordRule, parse_staff, validate_loot_value


COMPONENTS = {
    "staff_portal": ({"policy": "document", "directory": "directory", "service": "service"},
                    {"rule", "staff"}),
    "account_setup": ({"account": "account"}, {"username", "password"}),
    "ssh_configuration": ({"service": "service"}, set()),
    "credential_document": ({"document": "document", "service": "service"},
                            {"username", "password"}),
    # No consumed values: the misconfiguration is the account dependency plus
    # fixed public paths, so construction secrets never enter this component.
    "writable_cron": ({"script": "file", "job": "job", "proof_directory": "directory",
                       "service": "service"}, set()),
}
MECHANISMS = {
    "read_policy": ({}, "rule", "rule"),
    "download_staff": ({}, "staff", "staff"),
    "format_passwords": ({"rule": "rule", "staff": "staff"}, "candidates", "credentials"),
    "ssh_authenticate": ({"credentials": "credentials"}, "access", "ssh_access"),
    "read_credential_document": ({}, "credentials", "credentials"),
    # Output format comes from the owning atom's contract yield.
    "atom_acquire": ({}, "loot", None),
    "cron_escalate": ({"access": "ssh_access", "credentials": "credentials"},
                      "root", "root_execution"),
}


def _atom_contract(atom_id: str):
    from goe.scenario.atom_contract import atom_loot_contract

    contract = atom_loot_contract(atom_id)
    if contract is None:
        raise ValueError(f"atom has no loot contract: {atom_id}")
    return contract


def _contract_principal(scoped, component, values) -> str | None:
    """The principal a contract yield/prerequisite names, bound for one component."""
    if scoped.principal is not None:
        return scoped.principal
    if scoped.principal_from is None:
        return None
    value = values[component.consumes[scoped.principal_from]]
    if not isinstance(value, LiteralValue) or not isinstance(value.value, str):
        raise ValueError(f"principal_from must bind a literal principal: {component.id}")
    return value.value


def _is_web_atom(atom_id: str) -> bool:
    from goe.construction_crew.atoms import _ATOMS_DIR

    return any(p.parent.name == "web_vulnerabilities" for p in _ATOMS_DIR.rglob(f"{atom_id}.md"))


def _check_atom_runtime(component, system) -> None:
    runtime = component.atom_runtime
    if _is_web_atom(component.atom) != (runtime != "system"):
        raise ValueError(f"atom {component.atom} needs a "
                         f"{'web' if _is_web_atom(component.atom) else 'system'} runtime, "
                         f"not {runtime}")
    if runtime != "system":
        from goe.runtimes.registry import get_registry

        port = get_registry().get_template(runtime).get("port")
        if component.port != port:
            raise ValueError(f"{runtime} components serve on port {port}: {component.id}")
        if port not in system.network.exposed_ports + system.network.internal_ports:
            raise ValueError(f"atom component port must be declared on its system: {component.id}")


def load_scenario(path: str | Path) -> ScenarioSpec:
    return ScenarioSpec.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


def _index(items, label):
    result = {}
    for item in items:
        if item.id in result:
            raise ValueError(f"duplicate {label} id: {item.id}")
        result[item.id] = item
    return result


def _known(mapping, key, label):
    if key not in mapping:
        raise ValueError(f"unknown {label}: {key}")
    return mapping[key]


def ordered_dependencies(dependencies: dict[str, set[str]], label: str) -> list[str]:
    remaining = {key: set(value) for key, value in dependencies.items()}
    order = []
    while remaining:
        ready = sorted(key for key, deps in remaining.items() if not deps)
        if not ready:
            raise ValueError(f"{label} cycle: {', '.join(sorted(remaining))}")
        for key in ready:
            order.append(key)
            del remaining[key]
        for deps in remaining.values():
            deps.difference_update(ready)
    return order


def satisfied(requirement: Requirement, loot: dict, inventory: set) -> bool:
    if requirement.loot is not None:
        return loot[requirement.loot].key in inventory
    children = requirement.all if requirement.all is not None else requirement.any
    results = (satisfied(child, loot, inventory) for child in children)
    return all(results) if requirement.all is not None else any(results)


def compile_scenario(spec: ScenarioSpec) -> CompiledScenario:
    systems = _index(spec.systems, "system")
    objects = _index(spec.objects, "object")
    values = _index(spec.values, "value")
    components = _index(spec.components, "component")
    loot = _index(spec.loot, "loot")
    _index(spec.actions, "action")
    _index(spec.objectives, "objective")
    if not any(o.required for o in spec.objectives):
        raise ValueError("scenario must have a required objective")
    for system in spec.systems:
        if system.os != "ubuntu":
            raise ValueError("scenario templates currently support Ubuntu targets")
        if not system.id.replace("_", "").replace("-", "").isalnum() or system.id == "attacker":
            raise ValueError(f"invalid scenario system id: {system.id}")
        hostname = system.network.hostname
        if not hostname or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-." for c in hostname):
            raise ValueError(f"invalid system hostname: {hostname}")
        if any(not 1 <= p <= 65535 for p in system.network.exposed_ports + system.network.internal_ports):
            raise ValueError("invalid system port")
        # Services are installed by components, so undeclared behavior cannot leak in.
        if system.services:
            raise ValueError("scenario services must be owned by component templates")
    if len({s.network.hostname for s in spec.systems}) != len(spec.systems):
        raise ValueError("system hostnames must be unique")
    for obj in spec.objects:
        _known(systems, obj.scope.system, "object system")
        if obj.kind == "account" and obj.scope.principal is None:
            raise ValueError(f"account {obj.id} requires principal scope")

    value_deps = {}
    for value in spec.values:
        deps = set()
        if isinstance(value, DerivedValue):
            if value.transform not in DERIVATIONS:
                raise ValueError(f"unsupported derivation: {value.transform}")
            if set(value.inputs) != {"rule", "staff", "username"}:
                raise ValueError("string_format needs rule, staff, username bindings")
            for ref in value.inputs.values():
                _known(values, ref, "value")
                deps.add(ref)
        value_deps[value.id] = deps
    value_order = ordered_dependencies(value_deps, "value dependency")
    # Validate all deterministic value branches here. Validation never invokes
    # token generation; generated leaves remain unresolved until construction.
    known_values = {}
    for ref in value_order:
        value = values[ref]
        if isinstance(value, LiteralValue):
            known_values[ref] = value.value
        elif isinstance(value, DerivedValue) and all(v in known_values for v in value.inputs.values()):
            try:
                known_values[ref] = DERIVATIONS[value.transform](
                    {k: known_values[v] for k, v in value.inputs.items()})
            except (ValueError, KeyError) as exc:
                raise ValueError(f"invalid derived value {ref}: {exc}") from exc

    owners = {}
    contracts = {}
    for component in spec.components:
        system = _known(systems, component.system, "component system")
        if component.template == "atom":
            # Roles and consumed variables come from the atom's loot contract.
            contract = contracts[component.id] = _atom_contract(component.atom)
            roles, inputs = dict(contract.owns), set(contract.consumes)
            _check_atom_runtime(component, system)
        elif component.template not in COMPONENTS:
            raise ValueError(f"unsupported template: {component.template}")
        else:
            roles, inputs = COMPONENTS[component.template]
        if set(component.owns) != set(roles) or set(component.consumes) != inputs:
            raise ValueError(f"invalid resource/value bindings for {component.template}")
        for role, ref in component.owns.items():
            obj = _known(objects, ref, "owned resource")
            if ref in owners:
                raise ValueError(f"duplicate ownership of {ref}")
            if obj.kind != roles[role] or obj.scope.system != component.system:
                raise ValueError(f"resource kind/scope mismatch: {ref}")
            owners[ref] = component.id
        for ref in component.consumes.values():
            _known(values, ref, "consumed value")
        if component.template == "staff_portal":
            if component.port not in system.network.exposed_ports + system.network.internal_ports:
                raise ValueError("portal port must be declared on its system")
            for role, validator in (("rule", PasswordRule.model_validate), ("staff", parse_staff)):
                value_ref = component.consumes[role]
                if value_ref in known_values:
                    validator(known_values[value_ref])
        if component.template == "ssh_configuration":
            if 22 not in system.network.exposed_ports + system.network.internal_ports:
                raise ValueError("SSH port 22 must be declared on its system")
            if not any(objects.get(r) and objects[r].kind == "account" for r in component.depends_on):
                raise ValueError("SSH configuration requires an account resource dependency")
        if component.template == "writable_cron":
            accounts = [objects[r] for r in component.depends_on
                        if r in objects and objects[r].kind == "account"]
            if len(component.depends_on) != 1 or len(accounts) != 1:
                raise ValueError("writable cron requires exactly one account resource dependency")
        if component.template == "credential_document":
            if component.port not in system.network.exposed_ports + system.network.internal_ports:
                raise ValueError("credential document port must be declared on its system")
            if not any(c.template == "account_setup" and c.system == component.system
                       and c.consumes["username"] == component.consumes["username"]
                       and c.consumes["password"] == component.consumes["password"]
                       for c in spec.components):
                raise ValueError("credential document must reuse the account's username and password values")
        if component.template == "account_setup":
            username = values[component.consumes["username"]]
            principal = objects[component.owns["account"]].scope.principal
            if not isinstance(username, LiteralValue) or username.value != principal:
                raise ValueError("account username must be a literal matching principal scope")
            password = values[component.consumes["password"]]
            # A generated password suits accounts whose credentials leak through
            # another component (e.g. an atom); a derived one must match the portal.
            if isinstance(password, GeneratedValue):
                pass
            elif not isinstance(password, DerivedValue) or password.inputs["username"] != username.id:
                raise ValueError("account password must derive from its username, rule, and staff")
            elif not any(c.template == "staff_portal" and c.system == component.system
                         and c.consumes == {k: password.inputs[k] for k in ("rule", "staff")}
                         for c in spec.components):
                raise ValueError("account password must use the portal's rule and staff values")
    if set(owners) != set(objects):
        raise ValueError(f"resources lack ownership: {', '.join(sorted(set(objects) - set(owners)))}")
    resource_deps = {}
    for component in spec.components:
        deps = set()
        for ref in component.depends_on:
            obj = _known(objects, ref, "resource dependency")
            if obj.scope.system != component.system:
                raise ValueError("resource dependency scope mismatch")
            deps.add(owners[ref])
        resource_deps[component.id] = deps
    component_order = ordered_dependencies(resource_deps, "construction")
    # This slice permits one portal and SSH service per system.
    for system_id in systems:
        for template in ("staff_portal", "ssh_configuration", "credential_document", "writable_cron"):
            if sum(c.system == system_id and c.template == template for c in spec.components) > 1:
                raise ValueError(f"duplicate {template} on {system_id}")

    canonical = {}
    for item in spec.loot:
        if item.scope.system is not None:
            _known(systems, item.scope.system, "loot system")
        kind = {"rule": "knowledge", "staff": "artifact", "credentials": "credential",
                "ssh_access": "capability", "root_execution": "capability"}.get(item.format)
        if kind and item.kind != kind:
            raise ValueError(f"loot kind/format mismatch: {item.id}")
        if item.format in {"credentials", "ssh_access", "root_execution"} and item.scope.system is None:
            raise ValueError(f"loot requires system scope: {item.id}")
        if item.format == "ssh_access" and item.scope.principal is None:
            raise ValueError("SSH access requires principal scope")
        if item.format == "root_execution" and item.scope.principal != "root":
            raise ValueError("root execution requires root principal scope")
        if item.key in canonical and canonical[item.key].format != item.format:
            raise ValueError("equivalent loot must have the same output format")
        canonical[item.key] = item

    def check_requirement(requirement, system=None):
        for ref in requirement.leaves():
            item = _known(loot, ref, "required loot")
            if system is not None and item.scope.system not in (None, system):
                raise ValueError(f"requirement scope mismatch: {ref}")

    for action in spec.actions:
        binding = action.implementation
        atom_yield = owner = None
        _known(systems, binding.system, "action system")
        check_requirement(action.requires, binding.system)
        if binding.mechanism not in MECHANISMS:
            raise ValueError(f"unsupported action mechanism: {binding.mechanism}")
        inputs, capture, output_format = MECHANISMS[binding.mechanism]
        if set(binding.inputs) != set(inputs):
            raise ValueError(f"invalid action inputs: {action.id}")
        for role, ref in binding.inputs.items():
            item = _known(loot, ref, "action input loot")
            if item.format != inputs[role] or item.scope.system not in (None, binding.system):
                raise ValueError(f"action input format/scope mismatch: {ref}")
            # An enabled action must always possess every explicitly bound input,
            # including requirements expressed through equivalent loot IDs.
            other_keys = set(canonical) - {item.key}
            if satisfied(action.requires, loot, other_keys):
                raise ValueError(f"action requirement does not guarantee input: {ref}")
        if binding.mechanism in ("read_policy", "download_staff", "ssh_authenticate",
                                 "read_credential_document", "cron_escalate"):
            obj = _known(objects, binding.resource, "action resource")
            owner = components[owners[obj.id]]
            expected = {"read_policy": ("staff_portal", "policy"),
                        "download_staff": ("staff_portal", "directory"),
                        "ssh_authenticate": ("ssh_configuration", "service"),
                        "read_credential_document": ("credential_document", "document"),
                        "cron_escalate": ("writable_cron", "script")}[binding.mechanism]
            if (obj.scope.system != binding.system or owner.template != expected[0]
                    or owner.owns[expected[1]] != obj.id):
                raise ValueError(f"action resource scope/template mismatch: {action.id}")
        elif binding.mechanism == "atom_acquire":
            obj = _known(objects, binding.resource, "action resource")
            owner = components[owners[obj.id]]
            if owner.template != "atom" or obj.scope.system != binding.system:
                raise ValueError(f"action resource scope/template mismatch: {action.id}")
            atom_yield = next((y for y in contracts[owner.id].yields if y.id == binding.atom_yield), None)
            if atom_yield is None:
                raise ValueError(f"unknown atom yield {binding.atom_yield} for {owner.atom}")
            for var, allowed in atom_yield.when.items():
                bound = values[owner.consumes[var]]
                if not isinstance(bound, LiteralValue) or bound.value not in allowed:
                    raise ValueError(f"atom yield {atom_yield.id} needs {var} to be a literal in "
                                     f"{allowed}: {action.id}")
            role = next(r for r, ref in owner.owns.items() if ref == obj.id)
            if role != atom_yield.source:
                raise ValueError(f"atom yield {atom_yield.id} comes from role {atom_yield.source}, "
                                 f"not {role}: {action.id}")
            # Every contract prerequisite must be guaranteed by the requirement.
            for prereq in atom_yield.requires:
                principal = _contract_principal(prereq, owner, values)
                matching = {item.key for item in spec.loot
                            if item.format == prereq.format and item.scope.system == binding.system
                            and (prereq.scope == "system" or item.scope.principal == principal)}
                if satisfied(action.requires, loot, set(canonical) - matching):
                    raise ValueError(f"action requirement does not guarantee atom prerequisite "
                                     f"{prereq.format}: {action.id}")
        elif binding.resource is not None:
            raise ValueError("local transform cannot bind a world resource")
        if binding.mechanism == "ssh_authenticate":
            if binding.principal is None or not any(
                obj.kind == "account" and obj.scope.system == binding.system
                and obj.scope.principal == binding.principal for obj in spec.objects
            ):
                raise ValueError("SSH action needs an existing scoped principal")
            if not any(objects[ref].kind == "account"
                       and objects[ref].scope.principal == binding.principal
                       for ref in owner.depends_on):
                raise ValueError("SSH service must depend on the action's principal account")
            creds = loot[binding.inputs["credentials"]]
            if creds.scope.principal not in (None, binding.principal):
                raise ValueError("SSH credential principal scope mismatch")
        elif binding.mechanism == "cron_escalate":
            # The script is writable by exactly the account the cron component
            # depends on, and the actor must reconnect as that principal with
            # the scoped SSH capability it already verified.
            account = objects[owner.depends_on[0]]
            if binding.principal != account.scope.principal:
                raise ValueError("cron escalation principal must be the cron component's account")
            if loot[binding.inputs["access"]].scope.principal != binding.principal:
                raise ValueError("cron escalation SSH access principal scope mismatch")
            if loot[binding.inputs["credentials"]].scope.principal not in (None, binding.principal):
                raise ValueError("cron escalation credential principal scope mismatch")
            if not any(c.template == "ssh_configuration" and c.system == binding.system
                       and account.id in c.depends_on for c in spec.components):
                raise ValueError("cron escalation requires an SSH service for its account")
        elif binding.principal is not None:
            raise ValueError("principal binding is supported only for SSH")
        reward_keys = set()
        for reward in action.rewards:
            item = _known(loot, reward.loot, "reward loot")
            if atom_yield is not None:
                if (reward.capture != capture or item.format not in atom_yield.formats
                        or item.kind != atom_yield.kind):
                    raise ValueError(f"reward does not match atom yield {atom_yield.id}: {action.id}")
                expected = (_contract_principal(atom_yield, owner, values)
                            if atom_yield.scope == "principal" else None)
                if item.scope.principal != expected:
                    raise ValueError(f"atom reward principal scope mismatch: {reward.loot}")
            elif reward.capture != capture or item.format != output_format:
                raise ValueError(f"unsupported reward capture/format: {action.id}")
            if item.scope.system != binding.system:
                raise ValueError(f"reward scope mismatch: {reward.loot}")
            if output_format == "ssh_access" and item.scope.principal != binding.principal:
                raise ValueError("SSH reward principal scope mismatch")
            if output_format == "root_execution" and item.scope.principal != "root":
                raise ValueError("root reward principal scope mismatch")
            if item.key in reward_keys:
                raise ValueError("duplicate equivalent rewards")
            reward_keys.add(item.key)

    inventory = set()
    for entry in spec.initial_inventory:
        item = _known(loot, entry.loot, "initial loot")
        validate_loot_value(item, entry.value)
        if item.key in inventory:
            raise ValueError("duplicate equivalent initial inventory")
        inventory.add(item.key)
    for objective in spec.objectives:
        check_requirement(objective.requires)
    acquired = set()
    remaining = sorted(spec.actions, key=lambda a: a.id)
    while remaining:
        enabled = [a for a in remaining if satisfied(a.requires, loot, inventory)]
        if not enabled:
            break
        for action in enabled:
            for reward in action.rewards:
                key = loot[reward.loot].key
                inventory.add(key)
                acquired.add(key)
            remaining.remove(action)
    for objective in spec.objectives:
        if objective.required and not satisfied(objective.requires, loot, acquired):
            raise ValueError(f"unreachable required objective: {objective.id}")

    plan = BuildPlan(value_order=value_order, tasks=[
        ConstructionTask(component=ref, dependencies=sorted(resource_deps[ref]))
        for ref in component_order
    ])
    return CompiledScenario(
        build_plan=plan,
        construction_mermaid=_construction_graph(spec, value_deps, resource_deps),
        progression_mermaid=_progression_graph(spec),
        reachable_loot=sorted(item.id for item in spec.loot if item.key in inventory),
    )


def _construction_graph(spec, value_deps, resource_deps) -> str:
    lines = ["flowchart TD"]
    nodes = {v.id: f"v{i}" for i, v in enumerate(spec.values)}
    tasks = {c.id: f"c{i}" for i, c in enumerate(spec.components)}
    for value in spec.values:
        lines.append(f'  {nodes[value.id]}["value: {value.id}"]')
        for ref in sorted(value_deps[value.id]):
            lines.append(f"  {nodes[ref]} --> {nodes[value.id]}")
    for component in spec.components:
        lines.append(f'  {tasks[component.id]}["{component.id}: {component.template}"]')
        for ref in sorted(set(component.consumes.values())):
            lines.append(f"  {nodes[ref]} --> {tasks[component.id]}")
        for ref in sorted(resource_deps[component.id]):
            lines.append(f"  {tasks[ref]} --> {tasks[component.id]}")
    return "\n".join(lines) + "\n"


def _progression_graph(spec) -> str:
    lines = ["flowchart TD", '  initial["Initial inventory"]']
    loot = {item.id: item for item in spec.loot}
    by_key = {}
    for item in spec.loot:
        if item.key not in by_key:
            node = f"l{len(by_key)}"
            by_key[item.key] = node
            lines.append(f'  {node}(["loot: {item.id}"])')
    gate_count = 0

    def requirement(req):
        nonlocal gate_count
        if req.loot is not None:
            return by_key[loot[req.loot].key]
        node = f"g{gate_count}"
        gate_count += 1
        operator = "AND" if req.all is not None else "OR"
        children = req.all if req.all is not None else req.any
        lines.append(f'  {node}{{"{operator if children else "No prerequisites"}"}}')
        for child in children:
            lines.append(f"  {requirement(child)} --> {node}")
        return node

    for entry in spec.initial_inventory:
        lines.append(f"  initial --> {by_key[loot[entry.loot].key]}")
    for index, action in enumerate(spec.actions):
        node = f"a{index}"
        lines.append(f'  {node}["action: {action.id}"]')
        lines.append(f"  {requirement(action.requires)} --> {node}")
        for reward in action.rewards:
            lines.append(f"  {node} --> {by_key[loot[reward.loot].key]}")
    for index, objective in enumerate(spec.objectives):
        lines.append(f'  o{index}[["objective: {objective.id}"]]')
        lines.append(f"  {requirement(objective.requires)} --> o{index}")
    return "\n".join(lines) + "\n"


def actor_program(spec: ScenarioSpec) -> ActorProgram:
    """Project only public topology and progression definitions across the boundary."""
    systems = {s.id: s for s in spec.systems}
    endpoints = {}
    public_resources = {}
    for component in spec.components:
        if component.template == "staff_portal":
            host = systems[component.system].network.hostname
            for role, path in (("policy", "/policy"), ("directory", "/directory")):
                endpoints[component.owns[role]] = f"http://{host}:{component.port}{path}"
        elif component.template == "credential_document":
            host = systems[component.system].network.hostname
            endpoints[component.owns["document"]] = f"http://{host}:{component.port}/credentials"
        elif component.template == "writable_cron":
            # Paths only: no account values or other construction inputs.
            public_resources[component.owns["script"]] = {
                "script_path": CRON_SCRIPT_PATH, "proof_path": ROOT_PROOF_PATH,
                "proof_directory": ROOT_PROOF_DIRECTORY}
    return ActorProgram(
        systems=[ActorSystem(id=s.id, host=s.network.hostname,
                             ports=s.network.exposed_ports + s.network.internal_ports)
                 for s in spec.systems],
        endpoints=endpoints, public_resources=public_resources, loot=spec.loot,
        actions=spec.actions,
        initial_inventory=spec.initial_inventory, objectives=spec.objectives,
    )
