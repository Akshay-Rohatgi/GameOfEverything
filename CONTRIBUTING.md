# Contributing to Game of Everything v2

Use a focused branch and conventional commit messages (`feat:`, `fix:`, `test:`, `docs:`, or `chore:`). Keep changes scoped to the v2 codebase in `goe/` and its supporting atoms, Docker images, fixtures, and tests.

Before submitting a change, run:

```bash
uv run pytest -m "not docker and not llm"
```

Changes that require Docker or Amazon Bedrock should include the relevant verification steps and note any credentials or services they require.

Changes to a distro profile, a service recipe, or anything in the distro portability layer should be smoke-tested in Docker (no Bedrock credits) before a live build, and the run reported:

```bash
python scripts/distro_smoke.py <distro>                       # single-host, all recipes
python scripts/distro_smoke.py multi web:rocky:nginx db:debian:postgres  # mixed-distro
```

See [docs/distros.md](docs/distros.md) for the distro model and how to add a distribution.
