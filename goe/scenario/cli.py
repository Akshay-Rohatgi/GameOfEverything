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
    commands.add_parser("atoms", help="List atoms usable as scenario components (with a loot contract)")


def atom_table() -> str:
    """One line per atom with a loot contract: runtime kind, what it yields, what it needs."""
    from goe.construction_crew.atoms import _ATOMS_DIR
    from goe.scenario.atom_contract import atom_loot_contract
    from goe.scenario.compiler import _is_web_atom

    lines, unconverted = [], []
    for path in sorted(_ATOMS_DIR.rglob("*.md"), key=lambda p: p.stem):
        contract = atom_loot_contract(path.stem)
        if contract is None:
            unconverted.append(path.stem)
            continue
        for item in contract.yields:
            principal = item.principal or (f"<{item.principal_from}>" if item.principal_from else "")
            needs = ", ".join(
                f"{r.format}" + (f" as <{r.principal_from}>" if r.principal_from else "")
                for r in item.requires) or "network reach"
            when = "; ".join(f"{k} in {v}" for k, v in item.when.items())
            lines.append(
                f"  {path.stem:26} {'web' if _is_web_atom(path.stem) else 'system':6} "
                f"{item.id}: {item.kind}/{'|'.join(item.formats)}"
                + (f" as {principal}" if principal else "")
                + f"  needs: {needs}" + (f"  when: {when}" if when else ""))
    return (f"Atoms with a loot contract ({len(set(l.split()[0] for l in lines))}):\n"
            + "\n".join(lines)
            + f"\n\nWithout a contract ({len(unconverted)}): {', '.join(unconverted)}\n")


def dispatch(args) -> None:
    from goe.bedrock import BedrockError
    from goe.scenario.compiler import compile_scenario, load_scenario
    from goe.scenario.package import run_scenario, test_scenario

    if args.scenario_command == "atoms":
        print(atom_table(), end="")
        return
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
    except BedrockError as exc:
        # Building atom components calls Bedrock; report it without a traceback.
        print(f"scenario error: building an atom component failed: {exc}", file=sys.stderr)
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
