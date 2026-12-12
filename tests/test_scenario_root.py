"""Fast tests for the writable-cron root step: no Docker, no AWS, no network.

Progression is driven through a fake procedure runner. The real ``Procedure``
model is only known here by the input ``actor.py`` validates and by the runner
result ``actor.py`` consumes, so the fake inspects
``procedure.model_dump(mode="json")`` recursively for step_id/command/url
instead of touching model attributes, and returns ``SimpleNamespace`` results
shaped exactly like ``actor._captures`` usage (passed/error/failed_step, plus
steps with passed/raw.error/outputs).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import goe.scenario.actor as actor_module
from goe.scenario.actor import execute_progression
from goe.scenario.compiler import actor_program, compile_scenario, load_scenario
from goe.scenario.models import InitialLoot, ScenarioSpec
from goe.scenario.transforms import format_passwords, parse_root_proof

FIXTURES = Path(__file__).parent / "fixtures" / "scenarios"
ROOT_FIXTURE = FIXTURES / "staff_policy_ssh_root.yaml"

# The fixture's rule and staff records, as the portal would serve them.
RULE = {"format": "{first_name}.{last_name}{suffix}", "parameters": {"suffix": "!2026"}}
STAFF = [
    {"username": "callie", "attributes": {"first_name": "Callie", "last_name": "Rivera"}},
    {"username": "jamie", "attributes": {"first_name": "Jamie", "last_name": "Chen"}},
]
PASSWORD = "Callie.Rivera!2026"


def _spec(mutate=None) -> ScenarioSpec:
    data = yaml.safe_load(ROOT_FIXTURE.read_text(encoding="utf-8"))
    if mutate is not None:
        mutate(data)
    return ScenarioSpec.model_validate(data)


def _by_id(items, item_id):
    return next(item for item in items if item["id"] == item_id)


def _program(spec=None):
    return actor_program(spec or _spec())


def _outcomes(report, action):
    return [outcome for outcome in report.actions if outcome.action == action]


def _met(report):
    return {outcome.objective: outcome.met for outcome in report.objectives}


def _root_value(report):
    return next(e.value for e in report.state.inventory if e.loot == "office_root_execution")


# --- fake procedure runner ---------------------------------------------------

def _find(node, key):
    """First string value for ``key`` anywhere in a dumped procedure."""
    if isinstance(node, dict):
        if isinstance(node.get(key), str):
            return node[key]
        for value in node.values():
            found = _find(value, key)
            if found is not None:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _find(value, key)
            if found is not None:
                return found
    return None


def _result(passed, outputs=None, error=None, step_id="step"):
    step = SimpleNamespace(passed=passed, raw=SimpleNamespace(error=error),
                           outputs=outputs or {})
    return SimpleNamespace(passed=passed, error=error,
                           failed_step=None if passed else step_id, steps=[step])


class FakeWorld:
    """Portal/leaked HTTP routes plus an SSH host with a cron job.

    The cron job is honest about the one thing that matters: the proof it
    returns carries the nonce extracted from the script the actor actually
    wrote, so a stale or invented nonce cannot pass by construction.
    """

    def __init__(self, *, policy_route=True, leaked_route=True,
                 script_writable=True, proof="valid"):
        self.policy_route = policy_route
        self.leaked_route = leaked_route
        self.script_writable = script_writable
        self.proof = proof  # "valid" | "absent" (job never fires) | "stale"
        self.written_nonce = None

    def __call__(self, procedure, env, context):
        dumped = procedure.model_dump(mode="json")
        step_id = _find(dumped, "step_id")
        url = _find(dumped, "url")
        command = _find(dumped, "command") or ""
        if url is not None:
            return self._http(url, step_id or "fetch")
        if step_id == "replace_cron_script" or "GOE_CRON_SCRIPT" in command:
            return self._write(command)
        if step_id == "read_root_proof" or "parent_writable" in command:
            return self._read_proof()
        # Anything else over SSH is the `id -un` authentication check.
        if PASSWORD in command:
            return _result(True, {"principal": "callie\n"})
        return _result(False, error="Permission denied (password).",
                       step_id=step_id or "authenticate")

    def _http(self, url, step_id):
        routes = {
            "/policy": (self.policy_route, "rule", RULE),
            "/directory": (self.policy_route, "staff", STAFF),
            "/credentials": (self.leaked_route, "credentials",
                             [{"username": "callie", "password": PASSWORD}]),
        }
        for path, (available, capture, body) in routes.items():
            if url.endswith(path):
                if not available:
                    return _result(False, error="connection refused", step_id=step_id)
                return _result(True, {capture: json.dumps(body)})
        return _result(False, error=f"unknown url: {url}", step_id=step_id)

    def _write(self, command):
        if PASSWORD not in command:
            return _result(False, error="Permission denied (password).",
                           step_id="replace_cron_script")
        if not self.script_writable:
            return _result(False, error="Permission denied", step_id="replace_cron_script")
        match = re.search(r"\b[0-9a-f]{32}\b", command)
        assert match, "cron script write carries no nonce"
        self.written_nonce = match.group(0)
        return _result(True, {"write": ""})

    def _read_proof(self):
        if self.proof == "absent" or self.written_nonce is None:
            return _result(False, error="test -f proof failed", step_id="read_root_proof")
        nonce = self.written_nonce
        if self.proof == "stale":
            nonce = "0" * 32 if nonce != "0" * 32 else "f" * 32
        text = f"{nonce}\n0\n0 644\n0 755\nparent_writable=no\n"
        return _result(True, {"proof": text})


def _short_poll(monkeypatch):
    monkeypatch.setattr(actor_module, "CRON_POLL_SECONDS", 0.05)
    monkeypatch.setattr(actor_module, "CRON_POLL_INTERVAL", 0.01)


# --- compilation -------------------------------------------------------------

@pytest.mark.parametrize("name", ["staff_policy_ssh.yaml",
                                  "staff_policy_or_credential.yaml",
                                  "staff_policy_ssh_root.yaml"])
def test_fixtures_compile(name):
    compiled = compile_scenario(load_scenario(FIXTURES / name))
    assert compiled.build_plan.tasks


def test_cron_builds_after_its_account():
    compiled = compile_scenario(_spec())
    order = [task.component for task in compiled.build_plan.tasks]
    assert order.index("account") < order.index("maintenance_cron")
    cron = next(t for t in compiled.build_plan.tasks if t.component == "maintenance_cron")
    assert cron.dependencies == ["account"]
    assert "office_root_execution" in compiled.reachable_loot


def test_cron_without_account_dependency_rejected():
    def mutate(data):
        _by_id(data["components"], "maintenance_cron")["depends_on"] = []
    with pytest.raises(ValueError, match="exactly one account"):
        compile_scenario(_spec(mutate))


def test_cron_with_non_account_dependency_rejected():
    def mutate(data):
        _by_id(data["components"], "maintenance_cron")["depends_on"] = ["ssh_service"]
    with pytest.raises(ValueError, match="exactly one account"):
        compile_scenario(_spec(mutate))


def test_escalation_principal_mismatch_rejected():
    def mutate(data):
        _by_id(data["actions"], "escalate_via_cron")["implementation"]["principal"] = "jamie"
    with pytest.raises(ValueError, match="principal must be the cron component's account"):
        compile_scenario(_spec(mutate))


def test_escalation_missing_access_input_rejected():
    def drop_input(data):
        del _by_id(data["actions"], "escalate_via_cron")["implementation"]["inputs"]["access"]
    with pytest.raises(ValueError, match="invalid action inputs"):
        compile_scenario(_spec(drop_input))

    def drop_requirement(data):
        # Input bound but not guaranteed by the requirement: an enabled
        # escalation could then run without verified SSH access.
        _by_id(data["actions"], "escalate_via_cron")["requires"] = {"loot": "password_candidates"}
    with pytest.raises(ValueError, match="does not guarantee input"):
        compile_scenario(_spec(drop_requirement))


@pytest.mark.parametrize("scope", [{"system": "office", "principal": "callie"},
                                   {"system": "office"}])
def test_root_loot_must_be_root_scoped(scope):
    def mutate(data):
        _by_id(data["loot"], "office_root_execution")["scope"] = scope
    with pytest.raises(ValueError, match="root principal scope"):
        compile_scenario(_spec(mutate))


@pytest.mark.parametrize("resource", ["maintenance_job", "ssh_service"])
def test_escalation_resource_must_be_cron_script(resource):
    def mutate(data):
        _by_id(data["actions"], "escalate_via_cron")["implementation"]["resource"] = resource
    with pytest.raises(ValueError, match="resource scope/template mismatch"):
        compile_scenario(_spec(mutate))


# --- actor projection --------------------------------------------------------

def test_actor_program_projects_paths_but_no_secrets():
    # The credential the fixture really derives, so the absence check below
    # is checking for the right string.
    derived = {c["username"]: c["password"] for c in format_passwords(RULE, STAFF)}
    assert derived["callie"] == PASSWORD

    program = _program()
    assert program.public_resources == {"maintenance_script": {
        "script_path": "/usr/local/bin/goe-maintenance.sh",
        "proof_path": "/var/lib/goe-root-proof/proof",
        "proof_directory": "/var/lib/goe-root-proof"}}
    dumped = json.dumps(program.model_dump(mode="json"))
    assert PASSWORD not in dumped
    assert "account_password" not in dumped  # no derived-value definition either
    assert "!2026" not in dumped             # nor the rule it derives from


# --- proof validation --------------------------------------------------------

NONCE = "0123456789abcdef" * 2


def _proof_text(nonce=NONCE, uid="0", file_stat="0 644", parent_stat="0 755",
                parent_writable="parent_writable=no"):
    return "\n".join([nonce, uid, file_stat, parent_stat, parent_writable]) + "\n"


def test_parse_root_proof_valid():
    assert parse_root_proof(_proof_text(), NONCE, "office", "/var/lib/goe-root-proof/proof") == {
        "system": "office", "principal": "root", "uid": 0, "nonce": NONCE,
        "proof_path": "/var/lib/goe-root-proof/proof"}


@pytest.mark.parametrize("text,match", [
    (_proof_text(nonce="f" * 32), "nonce does not match"),
    (_proof_text(uid="1000"), "not produced by UID 0"),
    (_proof_text(file_stat="1000 644"), "proof file is not root-owned"),
    (_proof_text(parent_stat="1000 755"), "proof directory is not root-owned"),
    (_proof_text(parent_stat="0 777"), "writable by group or other"),
    (_proof_text(file_stat="0 666"), "writable by group or other"),
    (_proof_text(parent_writable="parent_writable=yes"), "writable by the SSH principal"),
    ("root\n", "unexpected shape"),
    (_proof_text() + "extra\n", "unexpected shape"),
    ("", "unexpected shape"),
])
def test_parse_root_proof_rejects(text, match):
    with pytest.raises(ValueError, match=match):
        parse_root_proof(text, NONCE, "office", "/var/lib/goe-root-proof/proof")


# --- progression through the fake runner -------------------------------------

def test_full_progression_to_root():
    world = FakeWorld()
    report = execute_progression(_program(), env=None, procedure_runner=world)
    assert report.success, [(a.action, a.reason) for a in report.actions]
    assert _met(report) == {"access_as_callie": True, "execute_as_root": True}
    root = _root_value(report)
    assert root["uid"] == 0 and root["principal"] == "root"
    # The rewarded nonce is the one the actor wrote into the script.
    assert root["nonce"] == world.written_nonce


def test_policy_route_only_reaches_root():
    report = execute_progression(_program(), env=None,
                                 procedure_runner=FakeWorld(leaked_route=False))
    assert report.success, [(a.action, a.reason) for a in report.actions]
    assert not _outcomes(report, "fetch_leaked_credentials")[0].passed
    assert _outcomes(report, "derive_passwords")[0].passed
    assert _met(report)["execute_as_root"]


def test_leaked_route_only_reaches_root():
    report = execute_progression(_program(), env=None,
                                 procedure_runner=FakeWorld(policy_route=False))
    assert report.success, [(a.action, a.reason) for a in report.actions]
    assert _outcomes(report, "fetch_leaked_credentials")[0].passed
    assert not _outcomes(report, "derive_passwords")  # never enabled
    assert _met(report)["execute_as_root"]


def test_both_credential_routes_unavailable():
    report = execute_progression(
        _program(), env=None,
        procedure_runner=FakeWorld(policy_route=False, leaked_route=False))
    assert not report.success
    assert _met(report) == {"access_as_callie": False, "execute_as_root": False}
    assert not _outcomes(report, "escalate_via_cron")


def test_late_credential_recovery_reaches_root():
    # A wrong credential in the initial inventory fails authentication first;
    # credentials acquired later change the bound inputs and unlock a retry.
    program = _program().model_copy(update={"initial_inventory": [InitialLoot(
        loot="password_candidates",
        value=[{"username": "callie", "password": "not-the-password"}])]})
    report = execute_progression(program, env=None, procedure_runner=FakeWorld())
    assert report.success, [(a.action, a.reason) for a in report.actions]
    attempts = _outcomes(report, "authenticate_callie")
    assert [a.passed for a in attempts] == [False, True]
    assert _met(report)["execute_as_root"]


def test_script_write_failure_is_categorised():
    report = execute_progression(_program(), env=None,
                                 procedure_runner=FakeWorld(script_writable=False))
    assert not report.success
    assert _met(report) == {"access_as_callie": True, "execute_as_root": False}
    assert _outcomes(report, "escalate_via_cron")[0].reason.startswith("script-write:")


def test_scheduler_failure_is_categorised(monkeypatch):
    _short_poll(monkeypatch)
    report = execute_progression(_program(), env=None,
                                 procedure_runner=FakeWorld(proof="absent"))
    assert not report.success
    assert _met(report)["execute_as_root"] is False
    assert _outcomes(report, "escalate_via_cron")[0].reason.startswith("scheduler:")


def test_stale_proof_failure_is_categorised(monkeypatch):
    _short_poll(monkeypatch)
    # A root-owned proof from some earlier attempt: right shape, wrong nonce.
    report = execute_progression(_program(), env=None,
                                 procedure_runner=FakeWorld(proof="stale"))
    assert not report.success
    assert _met(report)["execute_as_root"] is False
    reason = _outcomes(report, "escalate_via_cron")[0].reason
    assert reason.startswith("proof-validation:") and "nonce" in reason


def test_fresh_nonce_across_two_runs():
    nonces = []
    for _ in range(2):
        world = FakeWorld()
        report = execute_progression(_program(), env=None, procedure_runner=world)
        assert report.success
        nonces.append(_root_value(report)["nonce"])
    assert nonces[0] != nonces[1]
    assert all(re.fullmatch(r"[0-9a-f]{32}", nonce) for nonce in nonces)
