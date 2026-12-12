"""Accumulating inventory executor. Only the actor-facing projection is accepted."""

from __future__ import annotations

import copy
import json
import re
import secrets
import shlex
import time
from typing import Callable

from goe.models.procedure import Procedure
from goe.scenario.compiler import satisfied
from goe.scenario.models import (
    Acquisition, AcquiredLoot, ActionOutcome, ActionSpec, ActorContext, ActorProgram,
    ActorState, ExecutionReport, ObjectiveOutcome,
)
from goe.scenario.transforms import format_passwords, parse_root_proof, validate_loot_value


def action_context(program: ActorProgram, state: ActorState) -> ActorContext:
    return ActorContext(systems=program.systems, endpoints=program.endpoints,
                        public_resources=program.public_resources,
                        initial_inventory=program.initial_inventory,
                        inventory=state.inventory,
                        failed_logins=state.failed_logins).model_copy(deep=True)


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

# The job runs once a minute; poll well past two schedule boundaries so a
# write that lands just after a tick still has time to fire. Tests for the
# negative controls shorten this rather than waiting out a real deadline.
CRON_POLL_SECONDS = 150.0
CRON_POLL_INTERVAL = 5.0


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
    if binding.mechanism == "cron_escalate":
        # The script-write step, with placeholders for the two runtime values.
        # Proof polling repeats a read-only SSH check until the job fires.
        paths = program.public_resources[binding.resource]
        return _cron_write_procedure(action, program, "${acquired_password}",
                                     "${actor_nonce}", paths)
    return None


def _ssh_procedure(action: ActionSpec, program: ActorProgram, password: str,
                   remote: str = "id -un", step_id: str = "authenticate",
                   capture: str = "principal") -> Procedure:
    binding = action.implementation
    host = next(s.host for s in program.systems if s.id == binding.system)
    # Quoting is done after reading actor inventory; arbitrary acquired strings
    # cannot become shell commands or interpolation placeholders.
    command = " ".join(shlex.quote(p) for p in [
        "timeout", "20", "sshpass", "-p", password, "ssh",
        "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
        "-o", "ConnectTimeout=5", "-o", "PreferredAuthentications=password",
        "-o", "PubkeyAuthentication=no", "-o", "NumberOfPasswordPrompts=1",
        "-p", "22", "-l", binding.principal, host, remote,
    ])
    expect = [{"exit_code": 0}]
    if step_id == "authenticate":
        expect.append({"stdout_regex": f"^{binding.principal}\\r?\\n?$"})
    return Procedure.model_validate({"procedure": [{
        "step_id": step_id,
        "action": {"type": "exec_attacker", "command": command},
        "expect": {"all": expect},
        "outputs": {capture: "stdout"},
    }]})


def _cron_write_procedure(action, program, password: str, nonce: str, paths: dict) -> Procedure:
    """Replace the writable script's contents over SSH.

    Truncating in place (not renaming) is the point: the principal owns the
    file but not its root-owned directory. The script records this attempt's
    nonce and the UID it actually ran as, atomically, in a directory the
    principal cannot write.
    """
    proof = paths["proof_path"]
    remote = (
        f"cat > {paths['script_path']} <<'GOE_CRON_SCRIPT'\n"
        "#!/bin/sh\n"
        "umask 022\n"
        f"printf '%s\\n%s\\n' '{nonce}' \"$(id -u)\" > {proof}.tmp\n"
        f"mv {proof}.tmp {proof}\n"
        "GOE_CRON_SCRIPT"
    )
    return _ssh_procedure(action, program, password, remote,
                          step_id="replace_cron_script", capture="write")


def _cron_proof_procedure(action, program, password: str, paths: dict) -> Procedure:
    proof, directory = paths["proof_path"], paths["proof_directory"]
    remote = (
        f"test -f {proof} && cat {proof} && stat -c '%u %a' {proof} "
        f"&& stat -c '%u %a' {directory} "
        f"&& if test -w {directory}; then echo parent_writable=yes; "
        "else echo parent_writable=no; fi"
    )
    return _ssh_procedure(action, program, password, remote,
                          step_id="read_root_proof", capture="proof")


def _verified_password(action, program, candidates, env, procedure_runner) -> str | None:
    """The acquired candidate that really logs in as the scoped principal."""
    binding = action.implementation
    for candidate in candidates:
        if candidate["username"] != binding.principal:
            continue
        result = procedure_runner(_ssh_procedure(action, program, candidate["password"]),
                                  env, {})
        if not result.passed:
            continue
        try:
            captures = _captures(result)
        except ValueError:
            continue
        if isinstance(captures.get("principal"), str) and \
                captures["principal"].rstrip("\r\n") == binding.principal:
            return candidate["password"]
    return None


class _ProcedureFailure(ValueError):
    """A failed action that still has a reviewable procedure to report."""

    def __init__(self, reason: str, procedure):
        super().__init__(reason)
        self.procedure = procedure


def _cron_escalate(action, program, context, env, procedure_runner):
    """Reconnect as the verified principal, replace the cron script, and wait
    for the real root job. Returns (outputs, write procedure).

    Failures are prefixed by category -- authentication, script-write,
    scheduler, proof-validation -- so a report says which boundary held.
    Every actor operation goes through SSH; nothing here touches Docker.
    """
    binding = action.implementation
    access = _input(program, context, binding.inputs["access"])
    if access["system"] != binding.system or access["principal"] != binding.principal:
        raise ValueError("authentication: SSH capability does not match the escalation scope")
    paths = context.public_resources[binding.resource]
    password = _verified_password(action, program,
                                  _input(program, context, binding.inputs["credentials"]),
                                  env, procedure_runner)
    if password is None:
        raise ValueError("authentication: no acquired credential logs in as "
                         f"{binding.principal}")
    nonce = secrets.token_hex(16)
    procedure = _cron_write_procedure(action, program, password, nonce, paths)
    if not procedure_runner(procedure, env, {}).passed:
        raise _ProcedureFailure(f"script-write: {paths['script_path']} is not writable "
                                f"by {binding.principal} over SSH", procedure)
    deadline = time.monotonic() + CRON_POLL_SECONDS
    invalid = None
    while True:
        result = procedure_runner(_cron_proof_procedure(action, program, password, paths),
                                  env, {})
        if result.passed:
            try:
                text = _captures(result).get("proof")
                return {"root": parse_root_proof(text, nonce, binding.system,
                                                 paths["proof_path"])}, procedure
            except (ValueError, AttributeError) as exc:
                # A stale proof may still be overwritten by the next tick, so
                # keep polling; remember why it was rejected for the report.
                invalid = str(exc)
        if time.monotonic() >= deadline:
            if invalid is not None:
                raise _ProcedureFailure(f"proof-validation: {invalid}", procedure)
            raise _ProcedureFailure("scheduler: no root proof appeared within "
                                    f"{CRON_POLL_SECONDS:g}s of replacing the script",
                                    procedure)
        time.sleep(min(CRON_POLL_INTERVAL, max(0.0, deadline - time.monotonic())))


def login_key(binding) -> str:
    return f"{binding.system}/{binding.principal}"


# A refused password shows up as sshpass exit 5, or as ssh exit 255 with its
# authentication-failure message (seen against the lab's OpenSSH with
# NumberOfPasswordPrompts=1). Connection errors also exit 255 but with other
# messages, and timeouts exit 124: those may be transient, so stay retryable.
SSHPASS_REJECTED = 5
SSH_ERROR = 255
SSH_AUTH_FAILURE = re.compile(r"Permission denied \(")


def _login_rejected(result) -> bool:
    """True only when the server certainly refused this password."""
    for step in result.steps:
        code = getattr(step.raw, "exit_code", None)
        if code == SSHPASS_REJECTED:
            return True
        if code == SSH_ERROR and SSH_AUTH_FAILURE.search(getattr(step.raw, "stderr", "") or ""):
            return True
    return False


def execute_action(action: ActionSpec, program: ActorProgram, context: ActorContext,
                   env, procedure_runner: Callable | None = None) -> ActionOutcome:
    if procedure_runner is None:
        from goe.executor.runner import run
        procedure_runner = run
    procedure = None
    failed_logins: list[str] = []
    tried_procedures: list[Procedure] = []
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
            known_bad = set(context.failed_logins.get(login_key(binding), []))
            outputs = None
            for candidate in candidates:
                if candidate["username"] != binding.principal or candidate["password"] in known_bad:
                    continue
                # Use no interpolation context for candidate data. The executor's
                # interpolation preserves unknown placeholders literally.
                procedure = _ssh_procedure(action, program, candidate["password"])
                tried_procedures.append(procedure)
                result = procedure_runner(procedure, env, {})
                captures = _captures(result) if result.passed else {}
                principal = captures.get("principal")
                if not isinstance(principal, str) or principal.rstrip("\r\n") != binding.principal:
                    if _login_rejected(result):
                        failed_logins.append(candidate["password"])
                        known_bad.add(candidate["password"])
                    continue
                outputs = {"access": {"system": binding.system,
                                      "principal": captures["principal"].rstrip("\r\n"),
                                      "protocol": "ssh"}}
                break
            if outputs is None:
                raise ValueError("SSH authentication did not verify the scoped principal")
        elif binding.mechanism == "cron_escalate":
            outputs, procedure = _cron_escalate(action, program, context, env,
                                                procedure_runner)
        else:
            raise ValueError(f"unsupported mechanism: {binding.mechanism}")
        loot = {item.id: item for item in program.loot}
        # Validate every reward before granting any of them.
        for reward in action.rewards:
            if reward.capture not in outputs:
                raise ValueError(f"missing capture: {reward.capture}")
            outputs[reward.capture] = validate_loot_value(loot[reward.loot], outputs[reward.capture])
        return ActionOutcome(action=action.id, passed=True, reason="verified action outputs",
                             outputs=outputs, procedure=procedure, failed_logins=failed_logins,
                             tried_procedures=tried_procedures)
    except Exception as exc:
        return ActionOutcome(action=action.id, passed=False, reason=str(exc),
                             procedure=getattr(exc, "procedure", procedure),
                             failed_logins=failed_logins, tried_procedures=tried_procedures)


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
        if outcome.failed_logins:
            state.failed_logins.setdefault(login_key(action.implementation), []).extend(
                outcome.failed_logins)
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
