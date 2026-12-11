"""Docker tests for the writable-cron root step.

UNVERIFIED: these were written in an environment without Docker and have not
been run. They are correct by construction against the contracts in
``goe/scenario/package.py`` (deploy_and_execute, its after_deploy test hook,
env.exec_in(system, command) -> (code, stdout, stderr)) and ``actor.py``
(failure-category prefixes, CRON_POLL_SECONDS), but the real topology
environment, procedure runner, and in-container cron/SSH behaviour still need
a first real run to confirm.

Negative controls use after_deploy to break the deployed world (repaired
permissions, a stopped daemon, a job running as the wrong user, a stale
proof); the actor itself only ever runs from the actor program over the
network. Routes are made truly unavailable by not deploying their components,
not by stubbing anything actor-facing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import goe.scenario.actor as actor_module
from goe.scenario.compiler import compile_scenario, load_scenario
from goe.scenario.construction import build_components, resolve_inputs
from goe.scenario.models import InitialLoot
from goe.scenario.package import deploy_and_execute, run_scenario
# Aliased: pytest would otherwise collect the imported test_scenario as a test.
from goe.scenario.package import test_scenario as replay_scenario

pytestmark = pytest.mark.docker

FIXTURE = Path(__file__).parent / "fixtures" / "scenarios" / "staff_policy_ssh_root.yaml"
SCRIPT = "/usr/local/bin/goe-maintenance.sh"
JOB = "/etc/cron.d/goe-maintenance"
PROOF = "/var/lib/goe-root-proof/proof"


def _recording_env_factory(torn_down):
    # Imported here, not at module top, so collecting this file (or running
    # the fast tests) never needs the container stack.
    from goe.container.topology_environment import TopologyEnvironment

    class RecordingEnvironment(TopologyEnvironment):
        def teardown(self):
            torn_down.append(self)
            super().teardown()

    return RecordingEnvironment


def _deploy(tmp_path, *, spec=None, exclude=(), after_deploy=None):
    spec = spec or load_scenario(FIXTURE)
    compiled = compile_scenario(spec)
    components = build_components(spec, resolve_inputs(spec, compiled.build_plan))
    components = [c for c in components if c.component not in exclude]
    output = tmp_path / "out"
    output.mkdir()  # deploy_and_execute writes its report into an existing dir
    torn_down = []
    report = deploy_and_execute(
        spec, components, output,
        env_factory=_recording_env_factory(torn_down), after_deploy=after_deploy)
    assert len(torn_down) == 1, "environment was not torn down exactly once"
    return report


def _exec(env, command):
    code, stdout, stderr = env.exec_in("office", command)
    if code != 0:
        # deploy_and_execute catches hook exceptions into report.error, and
        # every test below asserts report.error is None, so this surfaces.
        raise RuntimeError(f"after_deploy hook failed ({code}): {command}\n{stdout}{stderr}")


def _met(report):
    return {outcome.objective: outcome.met for outcome in report.objectives}


def _last(report, action):
    return [o for o in report.actions if o.action == action][-1]


def _root_nonce(report):
    return next(e.value["nonce"] for e in report.state.inventory
                if e.loot == "office_root_execution")


def _shorten_poll(monkeypatch, seconds=20.0):
    # Production polling (150s) spans two cron ticks. A control that can
    # never produce a fresh proof does not need to wait that out; the hook
    # itself verifies the breakage is in place before the actor runs.
    monkeypatch.setattr(actor_module, "CRON_POLL_SECONDS", seconds)


def _stop_cron(env):
    # A killed daemon can linger as a defunct entry when the container's PID 1
    # does not reap children, and pgrep still matches those. Only a live
    # (non-zombie) cron process counts as "still running".
    _exec(env, "pkill -x cron; "
               "for i in $(seq 1 20); do "
               "ps -C cron -o stat= | grep -qv '^Z' || exit 0; sleep 0.25; done; "
               "exit 1")


# --- credential routes to root -----------------------------------------------

def test_policy_route_alone_reaches_root(tmp_path):
    report = _deploy(tmp_path, exclude=("leaked_credentials",))
    assert report.error is None
    assert report.success, [(a.action, a.reason) for a in report.actions]
    assert not _last(report, "fetch_leaked_credentials").passed
    assert _met(report) == {"access_as_callie": True, "execute_as_root": True}


def test_leaked_route_alone_reaches_root(tmp_path):
    report = _deploy(tmp_path, exclude=("portal",))
    assert report.error is None
    assert report.success, [(a.action, a.reason) for a in report.actions]
    assert _last(report, "fetch_leaked_credentials").passed
    assert _met(report) == {"access_as_callie": True, "execute_as_root": True}


def test_both_credential_routes_unavailable(tmp_path):
    report = _deploy(tmp_path, exclude=("portal", "leaked_credentials"))
    assert report.error is None
    assert not report.success
    assert _met(report) == {"access_as_callie": False, "execute_as_root": False}
    assert not [a for a in report.actions if a.action == "escalate_via_cron"]


def test_late_credential_recovery_reaches_root(tmp_path):
    # A wrong initial credential fails real SSH authentication first;
    # credentials acquired later change the bound inputs and unlock a retry.
    spec = load_scenario(FIXTURE).model_copy(update={"initial_inventory": [InitialLoot(
        loot="password_candidates",
        value=[{"username": "callie", "password": "not-the-password"}])]})
    report = _deploy(tmp_path, spec=spec)
    assert report.error is None
    assert report.success, [(a.action, a.reason) for a in report.actions]
    attempts = [a for a in report.actions if a.action == "authenticate_callie"]
    assert [a.passed for a in attempts] == [False, True]
    assert _met(report)["execute_as_root"]


# --- negative controls ---------------------------------------------------------

def test_non_writable_script_blocks_escalation(tmp_path, monkeypatch):
    _shorten_poll(monkeypatch)

    def repair(env):
        _exec(env, f"chown root:root {SCRIPT} && test \"$(stat -c '%u %a' {SCRIPT})\" = '0 755'")

    report = _deploy(tmp_path, after_deploy=repair)
    assert report.error is None
    assert not report.success
    assert _met(report) == {"access_as_callie": True, "execute_as_root": False}
    assert _last(report, "escalate_via_cron").reason.startswith("script-write:")


def test_stopped_cron_blocks_escalation(tmp_path, monkeypatch):
    _shorten_poll(monkeypatch)
    report = _deploy(tmp_path, after_deploy=_stop_cron)
    assert report.error is None
    assert not report.success
    assert _met(report)["execute_as_root"] is False
    assert _last(report, "escalate_via_cron").reason.startswith("scheduler:")


def test_job_running_as_callie_produces_no_root_proof(tmp_path, monkeypatch):
    # Unlike the other controls this one must span a real cron tick: with a
    # ~20s poll the job might simply not have fired yet, which would prove
    # nothing. 75s guarantees at least one tick after the script write.
    _shorten_poll(monkeypatch, seconds=75.0)

    def demote(env):
        _exec(env, f"sed -i 's/ root / callie /' {JOB} && grep -q ' callie ' {JOB}")

    report = _deploy(tmp_path, after_deploy=demote)
    assert report.error is None
    assert not report.success
    assert _met(report)["execute_as_root"] is False
    # The job fires as callie, who cannot write the root-owned proof
    # directory, so no proof appears at all: a scheduler failure, not a
    # proof the validator has to reject.
    assert _last(report, "escalate_via_cron").reason.startswith("scheduler:")


def test_stale_root_proof_is_rejected(tmp_path, monkeypatch):
    _shorten_poll(monkeypatch)

    def plant_stale_proof(env):
        _stop_cron(env)  # nothing will overwrite the planted proof
        _exec(env, f"printf '%s\\n%s\\n' '{'0' * 32}' 0 > {PROOF} "
                   f"&& chown root:root {PROOF} && chmod 644 {PROOF}")

    report = _deploy(tmp_path, after_deploy=plant_stale_proof)
    assert report.error is None
    assert not report.success
    assert _met(report)["execute_as_root"] is False
    reason = _last(report, "escalate_via_cron").reason
    assert reason.startswith("proof-validation:") and "nonce" in reason


# --- replay --------------------------------------------------------------------

def test_replay_is_three_fresh_executions_with_distinct_nonces(tmp_path):
    output = tmp_path / "scenario"  # export_package creates it; must not pre-exist non-empty
    torn_down = []
    factory = _recording_env_factory(torn_down)
    reports = [run_scenario(FIXTURE, output, env_factory=factory),
               replay_scenario(output, env_factory=factory),
               replay_scenario(output, env_factory=factory)]
    assert len(torn_down) == 3, "each fresh execution must tear its environment down"
    for report in reports:
        assert report.error is None
        assert report.success, [(a.action, a.reason) for a in report.actions]
        assert all(d.passed for d in report.deployment)
        assert _met(report) == {"access_as_callie": True, "execute_as_root": True}
    # Fresh containers and fresh actor state each time, so no proof can be
    # carried over: every run's root evidence has its own nonce.
    assert len({_root_nonce(report) for report in reports}) == 3
