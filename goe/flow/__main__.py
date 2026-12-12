"""CLI entry point: ``python -m goe.flow run "..."`` (and the ``goe`` console script).

Usage:
    python -m goe.flow run "web app with SQL injection that leaks credentials"
    python -m goe.flow run --verbose "..."
    python -m goe.flow run --resume output/.checkpoints/<run_id>/
    python -m goe.flow run "..." --artifacts

    python -m goe.flow test output/<run_id>/
    python -m goe.flow test output/<run_id>/ --runtime flask
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def _available_distros() -> list[str]:
    """Distro names the --os flag accepts (from the DistroProfile registry)."""
    from goe.distros import available_distros

    return available_distros()


def main() -> None:
    parser = argparse.ArgumentParser(prog="goe", description="Game of Everything")
    sub = parser.add_subparsers(dest="command", required=True)
    from goe.scenario.cli import register_cli
    register_cli(sub)

    run_p = sub.add_parser("run", help="Plan and build a single-system environment")
    run_p.add_argument("request", nargs="?", default="", help="Natural language request")
    run_p.add_argument(
        "--resume", type=Path, default=None,
        help="Resume from a checkpoint dir (output/.checkpoints/<run_id>/)",
    )
    run_p.add_argument(
        "--os", dest="os_override", default=None,
        choices=_available_distros(),
        help="Force every system's OS to this distro (overrides what the planner "
             "infers from the request). Makes OS a deterministic build input.",
    )
    run_p.add_argument(
        "--verbose", "-v", action="store_true",
        help="Stream per-entity build_entity logs",
    )
    run_p.add_argument(
        "--expose-ports", nargs="*", default=None,
        help="Deploy with ports exposed on host for manual testing. "
             "Specify as host:container (e.g. --expose-ports 8080:3000 2222:22) "
             "or just port for 1:1 mapping. Auto-detects if none given.",
    )
    artifact_group = run_p.add_mutually_exclusive_group()
    artifact_group.add_argument(
        "--artifacts", dest="artifacts", action="store_true", default=None,
        help="Save workflow artifacts (overrides goe.toml [artifacts].enabled)",
    )
    artifact_group.add_argument(
        "--no-artifacts", dest="artifacts", action="store_false",
        help="Disable artifact saving for this run",
    )

    test_p = sub.add_parser(
        "test",
        help="Deploy and test an existing output directory (no LLM calls)",
    )
    test_p.add_argument(
        "out_dir", type=Path,
        help="Path to an existing output directory (output/<run_id>/)",
    )
    test_p.add_argument(
        "--runtime", default=None,
        help="Docker target runtime (ubuntu/flask/express/apache_php). "
             "Auto-detected from checkpoint when omitted.",
    )
    test_p.add_argument(
        "--expose-ports", nargs="*", default=None,
        help="Publish target container ports to the host for manual testing. "
             "Specify as host:container (e.g. --expose-ports 8080:3000 2222:22) "
             "or just port for 1:1 mapping. Auto-detects if none given.",
    )

    deploy_p = sub.add_parser("deploy", help="Deploy an existing output package")
    deploy_sub = deploy_p.add_subparsers(dest="provider", required=True)
    aws_p = deploy_sub.add_parser("aws", help="Deploy one EC2 instance per scenario system")
    aws_p.add_argument("out_dir", type=Path, help="Output package or run ID")
    aws_p.add_argument("--region", default=None, help="AWS region")
    aws_p.add_argument("--profile", default=None, help="AWS shared-credentials profile")
    aws_p.add_argument("--instance-type", default=None, help="EC2 instance type for all systems")
    aws_p.add_argument(
        "--attacker-cidr",
        default=None,
        help="IPv4 CIDR allowed to reach exposed ports (for example 203.0.113.5/32)",
    )
    aws_p.add_argument("--yes", action="store_true", help="Apply the Terraform plan without prompting")
    aws_p.add_argument(
        "--rollback-on-failure",
        action="store_true",
        help="Destroy infrastructure if provisioning or verification fails",
    )
    aws_p.add_argument(
        "--retry-provisioning",
        action="store_true",
        help="Reuse a failed deployment and rerun SSM provisioning/verification",
    )
    status_p = sub.add_parser("status", help="Show local and live AWS deployment status")
    status_p.add_argument("deployment", type=Path, help="Output package or run ID")
    status_p.add_argument("--profile", default=None, help="Override the stored AWS profile")

    destroy_p = sub.add_parser("destroy", help="Destroy an AWS deployment using its local state")
    destroy_p.add_argument("deployment", type=Path, help="Output package or run ID")
    destroy_p.add_argument("--profile", default=None, help="Override the stored AWS profile")
    destroy_p.add_argument("--yes", action="store_true", help="Destroy without prompting")

    args = parser.parse_args()

    if args.command == "run":
        _run(args)
    elif args.command == "test":
        _test(args)
    elif args.command == "deploy":
        _deploy_aws(args)
    elif args.command == "status":
        _deployment_status(args)
    elif args.command == "destroy":
        _destroy_deployment(args)
    elif args.command == "scenario":
        from goe.scenario.cli import dispatch
        dispatch(args)


def _resolve_deployment_dir(value: Path) -> Path:
    direct = Path(value).expanduser()
    if direct.is_dir():
        return direct.resolve()
    by_run_id = Path("output") / direct
    if by_run_id.is_dir():
        return by_run_id.resolve()
    return direct.resolve()


def _deployment_progress(message: str) -> None:
    print(f"[aws] {message}...")


def _deploy_aws(args) -> None:
    from goe.config import GoEConfig
    from goe.deploy.lifecycle import (
        DeploymentCancelled,
        DeploymentError,
        deploy,
        retry_provisioning,
    )

    config = GoEConfig.get()
    out_dir = _resolve_deployment_dir(args.out_dir)
    region = args.region or config.deploy_aws_region
    profile = args.profile or config.deploy_aws_profile or None
    instance_type = args.instance_type or config.deploy_aws_instance_type
    attacker_cidr = args.attacker_cidr or config.deploy_aws_attacker_cidr
    if not args.retry_provisioning and not attacker_cidr:
        print(
            "error: --attacker-cidr is required (or set GOE_ATTACKER_CIDR / "
            "[deploy.aws].attacker_cidr)",
            file=sys.stderr,
        )
        sys.exit(2)

    def confirm(plan: str) -> bool:
        print("\n--- Terraform plan ---")
        print(plan.rstrip())
        if args.yes:
            return True
        answer = input("\nApply this AWS plan? [y/N]: ")
        return answer.strip().lower() in {"y", "yes"}

    try:
        if args.retry_provisioning:
            result = retry_provisioning(
                out_dir,
                profile=args.profile,
                rollback_on_failure=args.rollback_on_failure,
                progress=_deployment_progress,
            )
        else:
            result = deploy(
                out_dir,
                region=region,
                profile=profile,
                instance_type=instance_type,
                attacker_cidr=attacker_cidr,
                rollback_on_failure=args.rollback_on_failure,
                confirm_plan=confirm,
                progress=_deployment_progress,
            )
    except DeploymentCancelled as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except (DeploymentError, FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"AWS deployment failed: {exc}", file=sys.stderr)
        if (out_dir / ".aws" / "manifest.json").is_file():
            print(f"State was preserved. Inspect with: goe status {out_dir}", file=sys.stderr)
            print(f"Tear down with: goe destroy {out_dir}", file=sys.stderr)
        else:
            print("No deployment manifest was created; Terraform apply did not start.", file=sys.stderr)
        sys.exit(1)

    print("\nAWS deployment ready")
    print(f"  Inventory: {out_dir / 'aws_inventory.json'}")
    for system_id, system in result.systems.items():
        address = system.public_ip or system.private_ip
        print(f"  {system_id}: {address} ({system.instance_id})")
    print(f"  Teardown:  goe destroy {out_dir}")


def _deployment_status(args) -> None:
    out_dir = _resolve_deployment_dir(args.deployment)
    from goe.deploy.lifecycle import status

    try:
        manifest, live = status(out_dir, profile=args.profile)
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"Unable to read AWS deployment status: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"AWS deployment {manifest.run_id}: {manifest.state.value}")
    print(f"  Account: {manifest.account_id}  Region: {manifest.region}")
    if manifest.error:
        print(f"  Error: {manifest.error}")
    for system_id, deployed in manifest.systems.items():
        current = live.get(deployed.instance_id, {})
        state = current.get("instance_state", "destroyed" if not live else "unknown")
        ssm = current.get("ssm_ready", deployed.ssm_ready)
        address = current.get("public_ip") or deployed.public_ip or deployed.private_ip
        print(
            f"  {system_id}: {state}, SSM={'online' if ssm else 'offline'}, "
            f"provision={deployed.provision_status.value}, address={address}"
        )
def _destroy_deployment(args) -> None:
    out_dir = _resolve_deployment_dir(args.deployment)
    from goe.deploy.lifecycle import destroy
    from goe.deploy.models import load_manifest

    try:
        manifest = load_manifest(out_dir)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Unable to load AWS deployment: {exc}", file=sys.stderr)
        sys.exit(1)
    if not args.yes:
        print(
            f"Destroy AWS deployment {manifest.run_id} in account {manifest.account_id}, "
            f"region {manifest.region}?"
        )
        if input("Continue? [y/N]: ").strip().lower() not in {"y", "yes"}:
            print("Destroy cancelled.")
            return
    try:
        result = destroy(out_dir, profile=args.profile, progress=_deployment_progress)
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"AWS destroy failed: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"AWS deployment {result.run_id} is {result.state.value}.")


def _run(args) -> None:
    import shutil

    from goe.artifacts.run import artifact_run
    from goe.flow.console import RunConsole
    from goe.flow.orchestrator import run as run_flow

    if not args.request and args.resume is None:
        print("error: provide a request or --resume <checkpoint_dir>", file=sys.stderr)
        sys.exit(2)

    if args.os_override is not None and args.resume is not None:
        print(
            "warning: --os is ignored with --resume (the checkpointed graph's OS is reused)",
            file=sys.stderr,
        )

    console = RunConsole()
    command = " ".join(sys.argv)
    with artifact_run("run", command, capture=args.artifacts) as (run_dir, _session):
        result = run_flow(
            args.request,
            resume_dir=args.resume,
            verbose=args.verbose,
            console=console,
            os_override=args.os_override,
        )
        if run_dir is not None and result.output_dir is not None:
            # Copy all package outputs, including the provider-neutral scripts,
            # playbooks, README, and the AWS deployment specification.
            for src in result.output_dir.iterdir():
                if src.is_file():
                    shutil.copy2(src, run_dir / src.name)

    if not result.success:
        if result.graph is None:
            print("\nRun failed during planning.", file=sys.stderr)
        elif result.chain_test is not None and hasattr(result.chain_test, "status"):
            from goe.models.report import ChainTestStatus
            if result.chain_test.status != ChainTestStatus.PASSED:
                reason = getattr(result.chain_test, "reason", None) or ""
                print(f"\nChain test FAILED: {reason}", file=sys.stderr)
            else:
                print("\nRun completed with entity build failures.", file=sys.stderr)
        else:
            print("\nRun completed with failures.", file=sys.stderr)
        if args.expose_ports is None:
            sys.exit(1)

    if args.expose_ports is not None and result.output_dir is not None:
        _deploy_with_exposed_ports(result, args.expose_ports)


def _deploy_with_exposed_ports(result, port_specs: list[str]) -> None:
    """After a run completes, redeploy the output with ports exposed for manual testing."""
    from goe.container.environment import TestEnvironment

    out_dir = result.output_dir
    deploy_sh_path = out_dir / "deploy.sh"
    if not deploy_sh_path.exists():
        print("[expose-ports] No deploy.sh found, skipping.", file=sys.stderr)
        return

    # Detect runtime from graph
    runtime = "system"
    if result.graph:
        runtimes = {e.runtime.value for e in result.graph.entities}
        if len(runtimes) == 1:
            runtime = runtimes.pop()

    if port_specs:
        expose_ports = _parse_port_specs(port_specs)
    else:
        port: int | None = None
        if runtime != "system":
            from goe.runtimes.registry import get_registry
            try:
                port = get_registry().port_for(runtime)
            except Exception:
                pass
        expose_ports = _detect_ports(out_dir, port)

    pairs = ", ".join(f"{hp}→:{cp}" for cp, hp in expose_ports.items())
    print(f"\n[expose-ports] Deploying with ports: {pairs}")

    deploy_sh = deploy_sh_path.read_text(encoding="utf-8")
    env = TestEnvironment(runtime=runtime, scope="manual_run", expose_ports=expose_ports)
    env.setup()
    try:
        exit_code, stdout, stderr = env.deploy(deploy_sh)
        if exit_code != 0:
            print(f"[expose-ports] Deploy FAILED (exit {exit_code})")
            if stderr.strip():
                print(f"--- stderr ---\n{stderr.strip()[:500]}")
        else:
            print(f"[expose-ports] Deploy OK — target={env.target_name}")
            print(f"[expose-ports] Ports on host: {pairs}")
        input("[expose-ports] Containers running — press Enter to tear down...")
    finally:
        env.teardown()


def _test(args) -> None:
    import yaml
    from goe.executor.runner import run as run_procedure
    from goe.models.procedure import Procedure

    out_dir = Path(args.out_dir).resolve()
    chain_playbook_path = out_dir / "chain_playbook.yaml"
    playbook_path = out_dir / "playbook.yaml"

    if chain_playbook_path.exists():
        _test_chain(args, out_dir, chain_playbook_path)
    else:
        _test_single(args, out_dir, playbook_path)


def _parse_port_specs(specs: list[str]) -> dict[int, int]:
    """Parse port specs like '8080:3000' or '22' into {container_port: host_port}."""
    mapping: dict[int, int] = {}
    for spec in specs:
        if ":" in spec:
            host_s, container_s = spec.split(":", 1)
            mapping[int(container_s)] = int(host_s)
        else:
            p = int(spec)
            mapping[p] = p
    return mapping


def _collect_ports_from_playbook(playbook_path: Path) -> set[int]:
    """Extract literal port numbers from a playbook YAML (URLs and commands)."""
    import re

    if not playbook_path.exists():
        return set()

    text = playbook_path.read_text(encoding="utf-8")
    ports: set[int] = set()

    # Literal ports in URLs: http://host:PORT/
    for m in re.finditer(r"https?://[^/:]+:(\d+)", text):
        ports.add(int(m.group(1)))

    # SSH -p PORT
    for m in re.finditer(r"-p\s+(\d+)", text):
        ports.add(int(m.group(1)))

    # nc/ncat host PORT
    for m in re.finditer(r"(?:nc|ncat)\s+\S+\s+(\d+)", text):
        ports.add(int(m.group(1)))

    return ports


def _detect_ports(out_dir: Path, runtime_port: int | None) -> dict[int, int]:
    """Auto-detect ports from playbook. Returns {container_port: host_port} (1:1)."""
    ports: set[int] = set()

    for name in ("playbook.yaml", "chain_playbook.yaml"):
        ports.update(_collect_ports_from_playbook(out_dir / name))

    if runtime_port:
        ports.add(runtime_port)

    if not ports:
        ports.add(22)

    return {p: p for p in sorted(ports)}


def _test_chain(args, out_dir: Path, chain_playbook_path: Path) -> None:
    """Replay the chain playbook against a full topology environment."""
    import yaml
    from goe.container.topology_environment import TopologyEnvironment
    from goe.executor.runner import run as run_procedure
    from goe.flow.chain_test import _build_systems_ctx
    from goe.models.procedure import Procedure

    # Load graph from checkpoint
    run_id = out_dir.name
    ckpt_path = out_dir.parent / ".checkpoints" / run_id / "state.json"
    if not ckpt_path.exists():
        print(f"error: no checkpoint found at {ckpt_path}", file=sys.stderr)
        sys.exit(2)

    from goe.flow.checkpoint import load_state
    state = load_state(ckpt_path)
    graph = state.graph

    chain_proc_data = yaml.safe_load(chain_playbook_path.read_text(encoding="utf-8"))
    chain_procedure = Procedure.model_validate(chain_proc_data)

    # Build per-system scripts from output dir
    per_system_scripts: dict[str, str] = {}
    deploy_sh = out_dir / "deploy.sh"
    if deploy_sh.exists():
        # Single-system deployed to all systems
        for s in graph.systems:
            per_system_scripts[s.id] = deploy_sh.read_text(encoding="utf-8")
    else:
        for s in graph.systems:
            p = out_dir / f"{s.id}_deploy.sh"
            if p.exists():
                per_system_scripts[s.id] = p.read_text(encoding="utf-8")

    print(f"[chain-test] topology: {len(graph.systems)} system(s), dir={out_dir}")
    systems_ctx = _build_systems_ctx(graph)

    expose: bool | dict[int, int] = _parse_port_specs(args.expose_ports) if args.expose_ports else (args.expose_ports is not None)
    env = TopologyEnvironment(graph, scope="manual_chain", expose_ports=expose)
    env.setup()
    try:
        if args.expose_ports is not None and env.port_map:
            for sys_id, mapping in env.port_map.items():
                pairs = ", ".join(f"{hp}→:{cp}" for cp, hp in mapping.items())
                print(f"[chain-test] {sys_id} ports on host: {pairs}")

        for system_id, script in per_system_scripts.items():
            print(f"[chain-test] Deploying system {system_id}…")
            ec, _out, err = env.deploy_system(system_id, script)
            if ec != 0:
                print(f"[chain-test] Deploy FAILED for {system_id} (exit {ec})")
                if err.strip():
                    print(f"--- stderr ---\n{err.strip()[:500]}")
                sys.exit(1)
            print(f"[chain-test] Deploy OK: {system_id}")

        ctx: dict = {
            "target_host": env.get_target_host(),
            "attacker_host": env.get_attacker_host(),
            "target_port": "",
            "systems": systems_ctx,
            "edges": {
                edge.id: {p: (pv.concrete or pv.structural) for p, pv in edge.params.items()}
                for edge in graph.edges
            },
        }

        print("\n[chain-test] Running chain procedure…")
        result = run_procedure(chain_procedure, env, ctx)

        for step in result.steps:
            status = "PASS" if step.passed else "FAIL"
            print(f"  [{status}] {step.step_id}: {step.reason}")
            if not step.passed:
                if step.raw.stdout:
                    print(f"         stdout: {step.raw.stdout[:500]}")
                if step.raw.stderr:
                    print(f"         stderr: {step.raw.stderr[:300]}")
                if step.raw.error:
                    print(f"         error:  {step.raw.error}")

        if result.error:
            print(f"  [ERROR] {result.error}")

        verdict = "PASSED" if result.passed else "FAILED"
        print(f"\n[chain-test] {verdict}")
        print(f"[chain-test] attacker={env.attacker_name}")
        input("[chain-test] Containers still running — press Enter to tear down...")
    finally:
        env.teardown()

    if not result.passed:
        sys.exit(1)


def _test_single(args, out_dir: Path, playbook_path: Path) -> None:
    """Replay per-entity playbook against a single TestEnvironment (original path)."""
    import yaml
    from goe.container.environment import TestEnvironment
    from goe.executor.runner import run as run_procedure
    from goe.models.procedure import Procedure

    deploy_sh_path = out_dir / "deploy.sh"

    if not deploy_sh_path.exists():
        print(f"error: {deploy_sh_path} not found", file=sys.stderr)
        sys.exit(2)
    if not playbook_path.exists():
        print(f"error: {playbook_path} not found", file=sys.stderr)
        sys.exit(2)

    deploy_sh = deploy_sh_path.read_text(encoding="utf-8")
    playbook: list[dict] = yaml.safe_load(playbook_path.read_text(encoding="utf-8")) or []

    # Auto-detect runtime from checkpoint when not specified
    runtime = args.runtime
    if runtime is None:
        run_id = out_dir.name
        ckpt_path = out_dir.parent / ".checkpoints" / run_id / "state.json"
        if ckpt_path.exists():
            from goe.flow.checkpoint import load_state
            state = load_state(ckpt_path)
            runtimes = {e.runtime.value for e in state.graph.entities}
            runtime = runtimes.pop() if len(runtimes) == 1 else "system"
        else:
            runtime = "system"

    port: int | None = None
    if runtime != "system":
        from goe.runtimes.registry import get_registry
        try:
            port = get_registry().port_for(runtime)
        except Exception:
            pass

    print(f"[test] runtime={runtime}  port={port or 'n/a'}  dir={out_dir}")

    expose_ports: dict[int, int] | None = None
    if args.expose_ports is not None:
        expose_ports = _parse_port_specs(args.expose_ports) if args.expose_ports else _detect_ports(out_dir, port)

    env = TestEnvironment(runtime=runtime, scope="manual_test", expose_ports=expose_ports)
    env.setup()
    try:
        if expose_ports:
            pairs = ", ".join(f"{hp}→:{cp}" for cp, hp in expose_ports.items())
            print(f"[test] Ports exposed on host: {pairs}")

        print("[test] Deploying...")
        exit_code, stdout, stderr = env.deploy(deploy_sh)
        if exit_code != 0:
            print(f"[test] Deploy FAILED (exit {exit_code})")
            if stdout.strip():
                print(f"--- stdout ---\n{stdout.strip()}")
            if stderr.strip():
                print(f"--- stderr ---\n{stderr.strip()}")
            sys.exit(1)
        print("[test] Deploy OK")

        ctx: dict = {
            "target_host": env.get_target_host(),
            "attacker_host": env.get_attacker_host(),
            "target_port": str(port) if port else "",
            "edges": {},
        }

        overall_passed = True
        for entry in playbook:
            entity_id = entry.get("entity_id", "unknown")
            proc_data = entry.get("procedure")
            if proc_data is None:
                print(f"[test] {entity_id}: no procedure, skipping")
                continue

            procedure = Procedure.model_validate(proc_data)
            print(f"\n[test] Running procedure: {entity_id}")
            result = run_procedure(procedure, env, ctx)

            for step in result.steps:
                status = "PASS" if step.passed else "FAIL"
                print(f"  [{status}] {step.step_id}: {step.reason}")
                if not step.passed:
                    if step.raw.stdout:
                        print(f"         stdout: {step.raw.stdout[:500]}")
                    if step.raw.stderr:
                        print(f"         stderr: {step.raw.stderr[:300]}")
                    if step.raw.error:
                        print(f"         error:  {step.raw.error}")

            if result.error:
                print(f"  [ERROR] {result.error}")

            verdict = "PASSED" if result.passed else "FAILED"
            print(f"[test] {entity_id}: {verdict}")
            if not result.passed:
                overall_passed = False

        print(f"\n[test] target={env.target_name}  attacker={env.attacker_name}")
        input("[test] Containers still running — press Enter to tear down...")
    finally:
        env.teardown()

    if not overall_passed:
        sys.exit(1)


if __name__ == "__main__":
    main()
