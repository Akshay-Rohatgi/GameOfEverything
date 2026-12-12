"""Scenario-only packages and fresh Docker run/replay lifecycle."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Callable

import yaml

from goe.scenario.actor import execute_progression, objective_outcomes, procedure_template
from goe.scenario.compiler import actor_program, compile_scenario, load_scenario
from goe.scenario.construction import build_components, resolve_inputs
from goe.scenario.models import (
    ActorState, BuildPlan, ComponentArtifact, DeploymentOutcome, ExecutionReport, ScenarioSpec,
)


def _json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def export_package(spec: ScenarioSpec, output: str | Path,
                   atom_builder: Callable | None = None) -> tuple[Path, list[ComponentArtifact]]:
    compiled = compile_scenario(spec)
    plan = resolve_inputs(spec, compiled.build_plan)
    components = build_components(spec, plan, atom_builder=atom_builder)
    output = Path(output)
    if output.exists() and any(output.iterdir()):
        raise ValueError("scenario output directory must be empty")
    output.mkdir(parents=True, exist_ok=True)
    (output / "scenario.yaml").write_text(yaml.safe_dump(spec.model_dump(mode="json"), sort_keys=False))
    _json(output / "manifest.json", {"format": "goe.scenario", "version": 1})
    _json(output / "construction-inputs.json", plan.model_dump(mode="json"))
    program = actor_program(spec)
    _json(output / "actor-program.json", program.model_dump(mode="json"))
    (output / "construction.mmd").write_text(compiled.construction_mermaid)
    (output / "progression.mmd").write_text(compiled.progression_mermaid)
    for component in components:
        directory = output / "components" / component.component
        directory.mkdir(parents=True)
        _json(directory / "artifact.json", component.artifact.model_dump(mode="json"))
        (directory / "deploy.sh").write_text(component.deploy_script)
        (directory / "readiness.sh").write_text(component.readiness_command + "\n")
    actions_dir = output / "actions"
    actions_dir.mkdir()
    for action in program.actions:
        procedure = procedure_template(action, program)
        if procedure is not None:
            data = procedure.model_dump(mode="json")
        elif action.implementation.mechanism == "atom_acquire":
            data = {"atom_acquire": action.implementation.atom_yield,
                    "resource": action.implementation.resource, "procedure": None}
        else:
            data = {"local_transform": action.implementation.mechanism,
                    "inputs": action.implementation.inputs}
        (actions_dir / f"{action.id}.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    (output / "README.md").write_text(
        f"# Scenario {spec.id}\n\n"
        "Replay with `goe scenario test <this-directory>`.\n\n"
        "`scenario.yaml` is the versioned definition. `construction-inputs.json` "
        "records values for construction and replay. `components/` contains the "
        "rendered artifacts, deployment scripts, and readiness checks. "
        "`actor-program.json` contains only public topology and progression definitions. "
        "`actions/` contains procedure templates and registered local transform bindings. "
        "Runtime SSH passwords are taken from acquired credential candidates. "
        "`construction.mmd` and `progression.mmd` are derived Mermaid graphs. "
        "`execution-report.json` records objective results and acquisition evidence.\n\n"
        "Every replay uses fresh containers and actor inventory. No model calls are made.\n"
    )
    return output, components


def load_package(output: str | Path) -> tuple[ScenarioSpec, list[ComponentArtifact]]:
    output = Path(output)
    manifest = json.loads((output / "manifest.json").read_text())
    if manifest != {"format": "goe.scenario", "version": 1}:
        raise ValueError("unsupported scenario package (legacy packages use goe test)")
    spec = load_scenario(output / "scenario.yaml")
    compiled = compile_scenario(spec)
    recorded_plan = BuildPlan.model_validate_json((output / "construction-inputs.json").read_text())
    if (recorded_plan.tasks != compiled.build_plan.tasks
            or recorded_plan.value_order != compiled.build_plan.value_order):
        raise ValueError("recorded construction plan does not match scenario")
    resolve_inputs(spec, compiled.build_plan, recorded=recorded_plan.resolved_inputs)
    components = []
    for task in recorded_plan.tasks:
        component = next(c for c in spec.components if c.id == task.component)
        directory = output / "components" / component.id
        from goe.models.artifacts import BuildArtifact
        artifact = BuildArtifact.model_validate_json((directory / "artifact.json").read_text())
        components.append(ComponentArtifact(
            component=component.id, system=component.system, artifact=artifact,
            deploy_script=(directory / "deploy.sh").read_text(),
            readiness_command=(directory / "readiness.sh").read_text().strip(),
        ))
    return spec, components


def _write_report(output: Path, report: ExecutionReport) -> None:
    _json(output / "execution-report.json", report.model_dump(mode="json"))
    directory = output / "executed-procedures"
    directory.mkdir(exist_ok=True)
    attempt = {}
    for action in report.actions:
        if action.procedure is None:
            continue
        attempt[action.action] = attempt.get(action.action, 0) + 1
        # A retried action (e.g. authentication recovering from a failed
        # attempt) must not overwrite its earlier attempt's evidence.
        name = (action.action if attempt[action.action] == 1
                else f"{action.action}-attempt{attempt[action.action]}")
        (directory / f"{name}.yaml").write_text(
            yaml.safe_dump(action.procedure.model_dump(mode="json"), sort_keys=False))
        # When one attempt ran several procedures (one per password tried),
        # keep each of them, not only the last.
        if len(action.tried_procedures) > 1:
            for index, tried in enumerate(action.tried_procedures, start=1):
                (directory / f"{name}-candidate{index}.yaml").write_text(
                    yaml.safe_dump(tried.model_dump(mode="json"), sort_keys=False))


def deploy_and_execute(spec: ScenarioSpec, components: list[ComponentArtifact], output: Path,
                       env_factory: Callable | None = None,
                       procedure_runner: Callable | None = None,
                       after_deploy: Callable | None = None) -> ExecutionReport:
    # after_deploy(env) is a test facility for negative controls (a stopped
    # daemon, repaired permissions). Actor operations never use it: they run
    # from the actor program, over the network, with acquired loot only.
    if env_factory is None:
        from goe.container.topology_environment import TopologyEnvironment
        env_factory = TopologyEnvironment
    program = actor_program(spec)
    # An unpredictable scope keeps concurrent runs from deleting each other's
    # containers via the existing topology cleanup mechanism.
    env = env_factory(spec, scope=f"scenario_{uuid.uuid4().hex[:12]}")
    deployments = []
    try:
        env.setup()
        for component in components:
            code, stdout, stderr = env.deploy_system(
                component.system, component.deploy_script, restart_services=False)
            if code == 0:
                code, ready_stdout, ready_stderr = env.exec_in(
                    component.system, component.readiness_command)
                stdout += ready_stdout
                stderr += ready_stderr
            deployments.append(DeploymentOutcome(component=component.component, passed=code == 0,
                                                 stdout=stdout, stderr=stderr))
            if code != 0:
                raise RuntimeError(f"component deployment/readiness failed: {component.component}")
        if after_deploy is not None:
            after_deploy(env)
        report = execute_progression(program, env, procedure_runner)
        report.deployment = deployments
    except Exception as exc:
        state = ActorState()
        report = ExecutionReport(success=False, state=state, actions=[],
                                 objectives=objective_outcomes(program, state),
                                 deployment=deployments, error=str(exc))
    finally:
        try:
            env.teardown()
        except Exception as exc:
            # A cleanup failure is material even after successful authentication.
            if "report" in locals():
                report.success = False
                report.error = f"{report.error + '; ' if report.error else ''}cleanup failed: {exc}"
    _write_report(output, report)
    return report


def run_scenario(spec_path: str | Path, output: str | Path,
                 atom_builder: Callable | None = None, **kwargs) -> ExecutionReport:
    spec = load_scenario(spec_path)
    output, components = export_package(spec, output, atom_builder=atom_builder)
    return deploy_and_execute(spec, components, output, **kwargs)


def test_scenario(output: str | Path, **kwargs) -> ExecutionReport:
    spec, components = load_package(output)
    return deploy_and_execute(spec, components, Path(output), **kwargs)
