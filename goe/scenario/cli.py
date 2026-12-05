"""The separate ``goe scenario`` namespace."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def register_cli(subparsers) -> None:
    scenario = subparsers.add_parser("scenario", help="Build and replay deterministic loot scenarios")
    commands = scenario.add_subparsers(dest="scenario_command", required=True)
    validate = commands.add_parser("validate", help="Validate and derive both graphs without Docker")
    validate.add_argument("spec", type=Path)
    run = commands.add_parser("run", help="Construct a fresh topology and execute progression")
    run.add_argument("spec", type=Path)
    run.add_argument("--output", type=Path, required=True)
    test = commands.add_parser("test", help="Redeploy a recorded scenario with fresh actor state")
    test.add_argument("directory", type=Path)


def dispatch(args) -> None:
    from goe.scenario.compiler import compile_scenario, load_scenario
    from goe.scenario.package import run_scenario, test_scenario

    try:
        if args.scenario_command == "validate":
            compiled = compile_scenario(load_scenario(args.spec))
            print("Scenario valid\n\nConstruction:\n" + compiled.construction_mermaid)
            print("Progression:\n" + compiled.progression_mermaid)
            return
        report = (run_scenario(args.spec, args.output) if args.scenario_command == "run"
                  else test_scenario(args.directory))
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"scenario error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    print(f"Scenario {'PASSED' if report.success else 'FAILED'}")
    for objective in report.objectives:
        print(f"  {objective.objective}: {'met' if objective.met else 'unmet'}")
    if report.error:
        print(report.error, file=sys.stderr)
    raise SystemExit(0 if report.success else 1)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m goe.scenario")
    sub = parser.add_subparsers(dest="command", required=True)
    register_cli(sub)
    # The module accepts the same namespace as the console script.
    args = parser.parse_args()
    dispatch(args)
