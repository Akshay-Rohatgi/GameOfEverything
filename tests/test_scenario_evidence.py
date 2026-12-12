"""What a package records when authentication fails and then recovers.

Simulated environment only: no Docker, no models.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from goe.executor.runner import run
from goe.scenario.models import ScenarioSpec
from goe.scenario.package import deploy_and_execute, export_package
from tests.test_scenario import SimulatedEnvironment

OR_FIXTURE = Path(__file__).parent / "fixtures/scenarios/staff_policy_or_credential.yaml"


def _corrupt_rule(procedure, environment, context):
    result = run(procedure, environment, context)
    for step in result.steps:
        if "rule" in step.outputs:
            value = json.loads(step.outputs["rule"])
            value["parameters"]["suffix"] = "definitely_wrong"
            step.outputs["rule"] = json.dumps(value)
    return result


def _recovering_run(tmp_path):
    data = yaml.safe_load(OR_FIXTURE.read_text())
    # Sorts after authenticate_callie, so the bad login happens first.
    next(a for a in data["actions"] if a["id"] == "fetch_leaked_credentials")["id"] = "zz_fetch"
    spec = ScenarioSpec.model_validate(data)
    output, components = export_package(spec, tmp_path / "pkg")
    report = deploy_and_execute(spec, components, output, env_factory=SimulatedEnvironment,
                                procedure_runner=_corrupt_rule)
    return output, report


def test_report_keeps_the_failed_attempt_before_the_recovery(tmp_path):
    output, report = _recovering_run(tmp_path)
    assert report.success
    recorded = json.loads((output / "execution-report.json").read_text())
    sequence = [(a["action"], a["passed"]) for a in recorded["actions"]]
    first_fail = sequence.index(("authenticate_callie", False))
    assert sequence[first_fail + 1:] == [("zz_fetch", True), ("authenticate_callie", True)]
    failure = recorded["actions"][first_fail]
    assert failure["reason"] == "SSH authentication did not verify the scoped principal"
    assert len(recorded["state"]["attempted_signatures"]["authenticate_callie"]) == 2


def test_each_attempt_gets_its_own_procedure_file(tmp_path):
    output, _ = _recovering_run(tmp_path)
    directory = output / "executed-procedures"
    names = sorted(p.name for p in directory.iterdir())
    assert names == ["authenticate_callie-attempt2.yaml", "authenticate_callie.yaml",
                     "download_staff.yaml", "read_policy.yaml", "zz_fetch.yaml"]
    first = (directory / "authenticate_callie.yaml").read_text()
    second = (directory / "authenticate_callie-attempt2.yaml").read_text()
    assert first != second  # the retry did not overwrite the failed attempt


def test_merged_credentials_name_every_producer(tmp_path):
    output, _ = _recovering_run(tmp_path)
    recorded = json.loads((output / "execution-report.json").read_text())
    entry = next(e for e in recorded["state"]["inventory"] if e["loot"] == "password_candidates")
    assert [c["action"] for c in entry["contributions"]] == ["derive_passwords", "zz_fetch"]
    assert entry["evidence"]["action"] == "derive_passwords"
    # Two bad derived candidates (one per staff member), then the leaked one.
    assert [(c["username"], c["password"]) for c in entry["value"]] == [
        ("callie", "Callie.Riveradefinitely_wrong"), ("jamie", "Jamie.Chendefinitely_wrong"),
        ("callie", "Callie.Rivera!2026")]


# -- retries skip passwords the server already rejected --

def _counting(runner, calls):
    def wrapped(procedure, environment, context):
        dumped = procedure.model_dump_json()
        if "sshpass" in dumped:
            calls.append(next(p for p in ("definitely_wrong", "!2026") if p in dumped))
        return runner(procedure, environment, context)
    return wrapped


def test_retry_does_not_repeat_a_rejected_password(tmp_path):
    data = yaml.safe_load(OR_FIXTURE.read_text())
    next(a for a in data["actions"] if a["id"] == "fetch_leaked_credentials")["id"] = "zz_fetch"
    spec = ScenarioSpec.model_validate(data)
    output, components = export_package(spec, tmp_path / "pkg")
    calls = []
    report = deploy_and_execute(spec, components, output, env_factory=SimulatedEnvironment,
                                procedure_runner=_counting(_corrupt_rule, calls))
    assert report.success
    # Attempt 1 tries the bad derived password; attempt 2 skips it.
    assert calls == ["definitely_wrong", "!2026"]
    assert report.state.failed_logins == {"office/callie": ["Callie.Riveradefinitely_wrong"]}
    first, second = [a for a in report.actions if a.action == "authenticate_callie"]
    assert first.failed_logins == ["Callie.Riveradefinitely_wrong"] and second.failed_logins == []


def test_a_transient_failure_does_not_blacklist_the_password():
    from types import SimpleNamespace

    from goe.scenario.actor import _login_rejected

    def result(code, stderr=""):
        return SimpleNamespace(steps=[SimpleNamespace(raw=SimpleNamespace(exit_code=code, stderr=stderr))])

    denied = ("Warning: Permanently added 'office' (ED25519) to the list of known hosts.\r\n"
              "callie@office: Permission denied (publickey,password).")  # recorded from Docker
    assert _login_rejected(result(5))                    # sshpass: password rejected
    assert _login_rejected(result(255, denied))          # ssh: authentication refused
    assert not _login_rejected(result(255, "ssh: connect to host office port 22: Connection refused"))
    assert not _login_rejected(result(255))              # ssh error with no message
    assert not _login_rejected(result(124))              # timeout
    assert not _login_rejected(SimpleNamespace(steps=[SimpleNamespace(raw=SimpleNamespace())]))


# -- every password tried within one attempt is kept --

def test_each_password_tried_in_one_attempt_gets_a_file(tmp_path):
    data = yaml.safe_load(OR_FIXTURE.read_text())
    # Both credential producers run before the login, so a single attempt tries
    # the bad derived password and then the leaked one.
    login = next(a for a in data["actions"] if a["id"] == "authenticate_callie")
    login["id"] = "zz_authenticate"
    # Runs after derive_passwords (bad candidates first) but before the login.
    next(a for a in data["actions"] if a["id"] == "fetch_leaked_credentials")["id"] = "zz_a_fetch"
    data["objectives"][0]["requires"] = {"loot": "callie_ssh_access"}
    spec = ScenarioSpec.model_validate(data)
    output, components = export_package(spec, tmp_path / "pkg")
    report = deploy_and_execute(spec, components, output, env_factory=SimulatedEnvironment,
                                procedure_runner=_corrupt_rule)
    assert report.success
    [attempt] = [a for a in report.actions if a.action == "zz_authenticate"]
    assert attempt.passed and len(attempt.tried_procedures) == 2

    directory = output / "executed-procedures"
    names = sorted(p.name for p in directory.iterdir() if p.name.startswith("zz_authenticate"))
    assert names == ["zz_authenticate-candidate1.yaml", "zz_authenticate-candidate2.yaml",
                     "zz_authenticate.yaml"]
    assert "definitely_wrong" in (directory / "zz_authenticate-candidate1.yaml").read_text()
    assert "!2026" in (directory / "zz_authenticate-candidate2.yaml").read_text()
    # The main file is still the last procedure, as before.
    assert (directory / "zz_authenticate.yaml").read_text() == \
        (directory / "zz_authenticate-candidate2.yaml").read_text()


def test_single_password_attempts_add_no_candidate_files(tmp_path):
    output, _ = _recovering_run(tmp_path)
    assert not list((output / "executed-procedures").glob("*-candidate*.yaml"))
