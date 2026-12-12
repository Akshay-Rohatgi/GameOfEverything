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
