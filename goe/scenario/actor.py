"""Accumulating inventory executor. Only the actor-facing projection is accepted."""

from __future__ import annotations

import copy
import json
import shlex
from typing import Callable

from goe.models.procedure import Procedure
from goe.scenario.compiler import satisfied
from goe.scenario.models import (
    Acquisition, AcquiredLoot, ActionOutcome, ActionSpec, ActorContext, ActorProgram,
    ActorState, ExecutionReport, ObjectiveOutcome,
)
from goe.scenario.transforms import format_passwords, validate_loot_value


def action_context(program: ActorProgram, state: ActorState) -> ActorContext:
    return ActorContext(systems=program.systems, endpoints=program.endpoints,
                        initial_inventory=program.initial_inventory,
                        inventory=state.inventory).model_copy(deep=True)


def _input(program, context, ref):
    loot = {item.id: item for item in program.loot}
    key = loot[ref].key
    for entry in context.inventory:
        if loot[entry.loot].key == key:
            return copy.deepcopy(entry.value)
    raise ValueError(f"required actor input is missing: {ref}")


def _captures(result) -> dict:
    if not result.passed:
        raise ValueError(result.error or f"procedure failed at {result.failed_step}")
    if any(not s.passed or s.raw.error for s in result.steps):
        raise ValueError("procedure contains a failed step")
    outputs = {}
    for step in result.steps:
        for name, value in step.outputs.items():
            if name in outputs:
                raise ValueError(f"ambiguous procedure capture: {name}")
            outputs[name] = value
    return outputs


_HTTP_CAPTURES = {"read_policy": "rule", "download_staff": "staff",
                  "read_credential_document": "credentials"}


def _http_procedure(action: ActionSpec, context: ActorContext) -> Procedure:
    capture = _HTTP_CAPTURES[action.implementation.mechanism]
    url = context.endpoints[action.implementation.resource]
    return Procedure.model_validate({"procedure": [{
        "step_id": "fetch",
        "action": {"type": "http_request", "method": "GET", "url": url},
        "expect": {"all": [{"status": 200}, {"exit_code": 0}]},
        "outputs": {capture: "body"},
    }]})


def procedure_template(action: ActionSpec, program: ActorProgram) -> Procedure | None:
    """Reviewable package procedure; runtime SSH candidates come from actor loot."""
    binding = action.implementation
    if binding.mechanism in ("read_policy", "download_staff", "read_credential_document"):
        return _http_procedure(action, action_context(program, ActorState()))
    if binding.mechanism == "ssh_authenticate":
        return _ssh_procedure(action, program, "${acquired_password}")
    return None


def _ssh_procedure(action: ActionSpec, program: ActorProgram, password: str) -> Procedure:
    binding = action.implementation
    host = next(s.host for s in program.systems if s.id == binding.system)
    # Quoting is done after reading actor inventory; arbitrary acquired strings
    # cannot become shell commands or interpolation placeholders.
    command = " ".join(shlex.quote(p) for p in [
        "timeout", "20", "sshpass", "-p", password, "ssh",
        "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
        "-o", "ConnectTimeout=5", "-o", "PreferredAuthentications=password",
        "-o", "PubkeyAuthentication=no", "-o", "NumberOfPasswordPrompts=1",
        "-p", "22", "-l", binding.principal, host, "id -un",
    ])
    return Procedure.model_validate({"procedure": [{
        "step_id": "authenticate",
        "action": {"type": "exec_attacker", "command": command},
        "expect": {"all": [{"exit_code": 0}, {"stdout_regex": f"^{binding.principal}\\r?\\n?$"}]},
        "outputs": {"principal": "stdout"},
    }]})


def execute_action(action: ActionSpec, program: ActorProgram, context: ActorContext,
                   env, procedure_runner: Callable | None = None) -> ActionOutcome:
    if procedure_runner is None:
        from goe.executor.runner import run
        procedure_runner = run
    procedure = None
    try:
        binding = action.implementation
        proc_ctx = {"systems": {s.id: {"host": s.host, "port": str(s.ports[0]) if s.ports else ""}
                                for s in context.systems},
                    "attacker_host": "attacker", "target_host": "", "target_port": ""}
        if binding.mechanism in ("read_policy", "download_staff", "read_credential_document"):
            procedure = _http_procedure(action, context)
            captures = _captures(procedure_runner(procedure, env, proc_ctx))
            outputs = {key: json.loads(value) for key, value in captures.items()}
        elif binding.mechanism == "format_passwords":
            outputs = {"candidates": format_passwords(
                _input(program, context, binding.inputs["rule"]),
                _input(program, context, binding.inputs["staff"]),
            )}
        elif binding.mechanism == "ssh_authenticate":
            candidates = _input(program, context, binding.inputs["credentials"])
            outputs = None
            for candidate in candidates:
                if candidate["username"] != binding.principal:
                    continue
                # Use no interpolation context for candidate data. The executor's
                # interpolation preserves unknown placeholders literally.
                procedure = _ssh_procedure(action, program, candidate["password"])
                result = procedure_runner(procedure, env, {})
                if not result.passed:
                    continue
                captures = _captures(result)
                if not isinstance(captures.get("principal"), str):
                    continue
                if captures["principal"].rstrip("\r\n") != binding.principal:
                    continue
                outputs = {"access": {"system": binding.system,
                                      "principal": captures["principal"].rstrip("\r\n"),
                                      "protocol": "ssh"}}
                break
            if outputs is None:
                raise ValueError("SSH authentication did not verify the scoped principal")
        else:
            raise ValueError(f"unsupported mechanism: {binding.mechanism}")
        loot = {item.id: item for item in program.loot}
        # Validate every reward before granting any of them.
        for reward in action.rewards:
            if reward.capture not in outputs:
                raise ValueError(f"missing capture: {reward.capture}")
            outputs[reward.capture] = validate_loot_value(loot[reward.loot], outputs[reward.capture])
        return ActionOutcome(action=action.id, passed=True, reason="verified action outputs",
                             outputs=outputs, procedure=procedure)
    except Exception as exc:
        return ActionOutcome(action=action.id, passed=False, reason=str(exc), procedure=procedure)


def objective_outcomes(program: ActorProgram, state: ActorState) -> list[ObjectiveOutcome]:
    loot = {item.id: item for item in program.loot}
    entries = {loot[e.loot].key: e for e in state.inventory if e.evidence is not None}

    def support(requirement):
        if requirement.loot is not None:
            entry = entries.get(loot[requirement.loot].key)
            return [entry.evidence] if entry else None
        children = requirement.all if requirement.all is not None else requirement.any
        evidence = []
        for child in children:
            found = support(child)
            if requirement.all is None:
                if found is not None:
                    return found
            elif found is None:
                return None
            else:
                evidence.extend(found)
        return evidence if requirement.all is not None else None

    outcomes = []
    for objective in program.objectives:
        evidence = support(objective.requires)
        unique = {e.action: e for e in evidence or []}
        outcomes.append(ObjectiveOutcome(objective=objective.id, required=objective.required,
                                         met=evidence is not None, evidence=list(unique.values())))
    return outcomes


def _input_signature(program: ActorProgram, context: ActorContext, action: ActionSpec) -> str | None:
    """None when an action has no dynamic inputs: such an action is tried at most once."""
    inputs = action.implementation.inputs
    if not inputs:
        return None
    try:
        values = {role: _input(program, context, ref) for role, ref in inputs.items()}
    except ValueError:
        return None
    return json.dumps(values, sort_keys=True)


def _merge_credentials(previous, new) -> list:
    """Union distinct (username, password) candidates across producers. A
    later producer's candidate for a username already tried with a different,
    incorrect password is kept rather than dropped: ssh_authenticate tries
    every candidate for the scoped principal and only verified access is ever
    rewarded, so an extra incorrect pair cannot grant anything by itself."""
    merged = list(previous)
    seen = {(candidate["username"], candidate["password"]) for candidate in merged}
    for candidate in new:
        key = (candidate["username"], candidate["password"])
        if key not in seen:
            merged.append(candidate)
            seen.add(key)
    return merged


def execute_progression(program: ActorProgram, env, procedure_runner: Callable | None = None) -> ExecutionReport:
    """Fresh state each time; stable enabled-action order; failed branches may be bypassed."""
    if not isinstance(program, ActorProgram):
        raise TypeError("actor execution requires an ActorProgram projection")
    loot = {item.id: item for item in program.loot}
    state = ActorState(inventory=[
        AcquiredLoot(loot=e.loot, value=validate_loot_value(loot[e.loot], e.value))
        for e in program.initial_inventory
    ])
    outcomes = []
    while True:
        objectives = objective_outcomes(program, state)
        if all(o.met for o in objectives if o.required):
            break
        keys = {loot[e.loot].key for e in state.inventory}
        context = action_context(program, state)
        candidates = []
        for action in program.actions:
            if action.id in state.succeeded_actions or not satisfied(action.requires, loot, keys):
                continue
            signature = _input_signature(program, context, action)
            tried = state.attempted_signatures.get(action.id, [])
            if signature is None:
                if action.id in state.attempted_actions:
                    continue
            elif signature in tried:
                continue
            candidates.append((action, signature))
        if not candidates:
            break
        candidates.sort(key=lambda pair: pair[0].id)
        action, signature = candidates[0]
        state.attempted_actions.append(action.id)
        if signature is not None:
            state.attempted_signatures.setdefault(action.id, []).append(signature)
        outcome = execute_action(action, program, action_context(program, state),
                                 env, procedure_runner)
        outcomes.append(outcome)
        if outcome.passed:
            state.succeeded_actions.append(action.id)
            evidence = Acquisition(action=action.id, outputs=outcome.outputs,
                                   procedure=outcome.procedure)
            state.acquisitions.append(evidence)
            for reward in action.rewards:
                item = loot[reward.loot]
                key = item.key
                # Keep evidence from the first successful producer, replacing
                # an equivalent initial entry that has no acquisition evidence.
                previous = next((e for e in state.inventory if loot[e.loot].key == key), None)
                if previous is not None and previous.evidence is not None:
                    if item.format == "credentials":
                        previous.value = _merge_credentials(previous.value, outcome.outputs[reward.capture])
                        previous.contributions.append(evidence)
                    continue
                if previous is not None:
                    state.inventory.remove(previous)
                state.inventory.append(AcquiredLoot(
                    loot=reward.loot, value=outcome.outputs[reward.capture], evidence=evidence,
                    contributions=[evidence]))
    return ExecutionReport(success=all(o.met for o in objectives if o.required),
                           state=state, actions=outcomes, objectives=objectives)
