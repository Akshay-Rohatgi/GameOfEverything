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
