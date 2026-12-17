# Game of Everything v2

Game of Everything (GoE) builds and validates intentionally vulnerable cybersecurity scenarios from natural-language requests. v2 models each scenario as an entity graph, builds the entities with direct Amazon Bedrock calls, validates their exploit procedures in Docker, and packages the result for use as a training environment.

Scenarios can span multiple hosts across different Linux distributions — Debian-family (Ubuntu, Debian, Linux Mint) and Red Hat–family (Rocky / RHEL) — including mixed-distro cross-host attack chains. See [distributions and multi-host scenarios](docs/distros.md).

Game of Everything was presented at [BSides LV 2026](https://bsideslv.org/talks#11f14a5d-7fd9-93aa-83c2-a3515226b64e) ([live demo](https://www.youtube.com/watch?t=4233&v=GweNsxSuR4o&feature=youtu.be)) and the slides are available [here](./GoE-BSides.pdf).

## Requirements

- Python 3.11 or later
- [uv](https://docs.astral.sh/uv/)
- Docker
- AWS credentials with access to the configured Amazon Bedrock model
- Terraform 1.5 or later (only when deploying generated scenarios to AWS)

## Setup

```bash
uv sync
cp goe.toml.example goe.toml
```

For development
```
uv sync --extra dev
```

Set the AWS and model configuration in `goe.toml`, or provide it through the standard AWS environment variables.

Agent calls default to Claude Sonnet 5.5. OS assignment and evaluation judging
default to Claude Haiku 5.5. Use `[models.v2_overrides]` or `GOE_MODEL_<ROLE>`
to select a different model for a role, such as Claude Opus 5.5 for `architect`.
Claude 5.5 calls omit sampling parameters and allow up to 16,384 output tokens,
including reasoning; explicit token limits still take precedence.

## Run v2

```bash
# Plan, build, validate, and package a scenario.
uv run goe run "web app with SQL injection that leaks credentials"

# Produce only a graph plan.
uv run python -m goe.planner "web app with SQL injection leading to credential theft"

# Build one fixture end to end.
uv run python -m goe.build --spec tests/fixtures/entities/sqli_express.yaml

# Re-test a generated output directory without model calls.
uv run goe test output/<run_id>/

# Deploy a validated package to AWS (one EC2 instance per system).
uv run goe deploy aws output/<run_id>/ --attacker-cidr 203.0.113.5/32

# Inspect or tear down that deployment using its local Terraform state.
uv run goe status output/<run_id>/
uv run goe destroy output/<run_id>/

# Run the fast test suite.
uv run pytest -m "not docker and not llm"

# Smoke-test the distro + service layers in Docker, with no model calls.
python scripts/distro_smoke.py rocky
python scripts/distro_smoke.py multi web:rocky:nginx db:debian:postgres
```

See [the v2 specification](docs/architecture/v2_spec.md), [entity graph model](docs/architecture/entity_graph_model.md), and [code architecture](docs/architecture/v2_code_architecture.md) for the architecture and workflow details.

See [distributions and multi-host scenarios](docs/distros.md) for supported distros,
the service-recipe capability matrix, mixed-distro cross-host chains, the smoke
harness, and how to add a distribution.

See [AWS deployment](docs/aws_deployment.md) before creating cloud resources. It covers
network exposure, credentials, local state, failure recovery, teardown, and costs.

## Opt-in loot scenarios

The deterministic scenario workflow uses a versioned YAML definition and makes no
Bedrock calls. Its first fixture collects a password policy and staff directory,
formats password candidates from those clues, and authenticates over SSH as `callie`.

```bash
goe scenario validate tests/fixtures/scenarios/staff_policy_ssh.yaml
goe scenario run tests/fixtures/scenarios/staff_policy_ssh.yaml --output output/staff-scenario
goe scenario test output/staff-scenario
```

Validation derives construction and progression graphs without Docker. Run and
test use fresh Docker containers and accumulating actor inventory, then clean up
the topology. The output directory includes the definition, recorded construction
inputs, component artifacts and scripts, Mermaid graphs, action procedures, and
an execution report with objective evidence. Replay uses recorded values and
starts with fresh actor state. Existing `goe run`, `goe test`, and AWS packages
keep their existing workflows; scenario packages use `goe scenario test`.

Other fixtures in `tests/fixtures/scenarios/` add a second, independently
deployed credential route (`staff_policy_or_credential.yaml`) and writable-cron
escalation to root (`staff_policy_ssh_root.yaml`).

### Atom-backed components (partial)

A scenario component can use `template: atom` to reference an atom from `atoms/`
that declares a `loot:` contract in its frontmatter (17 of 38 do). The compiler
checks the component and its `atom_acquire` actions against that contract.
Exporting builds such components with the construction crew's Architect and
Developer, which makes Bedrock calls; replay reuses the recorded build.

```bash
goe scenario atoms     # which atoms have a contract, what each yields and needs
goe scenario validate tests/fixtures/scenarios/atom_sqli_ssh_sudo.yaml
```

Atom-backed scenarios validate and export, but cannot run yet: `atom_acquire`
actions have no acquisition procedure. See the
[atom conversion survey](docs/architecture/atom_conversion_survey.md) and the
[scenario architecture](docs/architecture/scenario_architecture.md).

To test the scenario model and the atom contracts (prerequisites, fast and Docker
test commands, package contents, troubleshooting), see
[testing the loot-graph scenario model](docs/scenario_testing.md).
