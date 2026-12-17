# Testing the loot-graph scenario model

How to check the scenario workflow (`goe/scenario/`) and the atom loot
contracts. For how it is structured, see
[scenario architecture](architecture/scenario_architecture.md).

## Prerequisites

| Needed for | Requirement |
|---|---|
| Everything | `uv sync --extra dev` (or an existing `.venv`). Commands below use `uv run`; `.venv/bin/<cmd>` works too. |
| Validation, fast tests | Nothing else: no Docker, no AWS, no model calls. |
| `goe scenario run` / `test`, Docker tests | A running Docker daemon and **about 10 GB free disk**. The first run builds the Kali attacker image (`docker/attacker/Dockerfile`, about 4 GB). Any change to that Dockerfile forces a rebuild. |
| Exporting atom-backed scenarios | Bedrock access in `goe.toml`. The Architect and Developer build the atom component. |

## 1. Validate the fixtures (seconds, no Docker)

```bash
uv run goe scenario validate tests/fixtures/scenarios/staff_policy_ssh.yaml
uv run goe scenario validate tests/fixtures/scenarios/staff_policy_or_credential.yaml
uv run goe scenario validate tests/fixtures/scenarios/staff_policy_ssh_root.yaml
uv run goe scenario validate tests/fixtures/scenarios/atom_sqli_ssh_sudo.yaml
```

Each command prints `Scenario valid`, then the construction and progression
graphs as Mermaid. You can paste them into any Mermaid viewer. An invalid spec
prints `scenario error: …` and exits 2.

| Fixture | What it exercises |
|---|---|
| `staff_policy_ssh.yaml` | Password policy plus staff directory, then formatted candidates, then SSH as `callie`. |
| `staff_policy_or_credential.yaml` | Adds a second, independently deployed route to the same SSH credential (OR requirement, provenance merging). |
| `staff_policy_ssh_root.yaml` | Adds writable-cron escalation to a root objective. |
| `atom_sqli_ssh_sudo.yaml` | Atom-backed components (`sqli_union` on Flask, `sudoers_no_passwd`). Validates only; see [Limitations](#limitations). |

To list which atoms can be used as components, and what each yields and needs:

```bash
uv run goe scenario atoms
```

## 2. Fast tests (seconds, no Docker or models)

```bash
uv run pytest tests/test_scenario.py tests/test_scenario_atoms.py \
  tests/test_atom_contract.py tests/test_scenario_evidence.py \
  tests/test_scenario_compat.py tests/test_scenario_root.py \
  tests/test_scenario_cli.py -m "not docker and not llm"
```

These tests use a simulated environment and a stand-in atom builder.
`uv run pytest -m "not docker and not llm"` runs them along with the rest of
the fast suite.

| File | Covers |
|---|---|
| `test_scenario.py`, `test_scenario_root.py` | Spec validation, both graphs, the actor boundary, progression, retries, root objective. |
| `test_scenario_evidence.py` | Credential provenance and per-attempt and per-candidate evidence files. |
| `test_atom_contract.py` | Every `loot:` contract parses. Each converted atom compiles in a minimal scenario. Compiler rejections. |
| `test_scenario_atoms.py` | Atom components are built with a fake builder, exported, and replayed without a model call. |
| `test_scenario_compat.py` | Version-1 packages in `tests/fixtures/packages/` still load and replay. |
| `test_scenario_cli.py` | `goe scenario` output and exit codes, including Bedrock errors. |
| `test_atoms.py` | The `loot:` key is stripped from atom prompts. |

## 3. Docker tests (about 20 minutes)

```bash
uv run pytest tests/test_scenario_docker.py tests/test_scenario_root_docker.py \
  tests/test_scenario_compat.py -m docker
```

These deploy real containers on an isolated bridge network. There are 19
tests:

- Each credential route alone, then both together.
- A wrong password earns nothing.
- Recovery after a real failed SSH login.
- Root through cron.
- Negative controls: script not writable, cron stopped, job running as a non-root user, stale proof.
- Replay as three fresh executions with distinct nonces.
- Replay of the checked-in version-1 root package.

The tests remove their own containers and networks.

## 4. Run a scenario end to end (Docker)

```bash
uv run goe scenario run tests/fixtures/scenarios/staff_policy_ssh.yaml --output output/staff-scenario
uv run goe scenario test output/staff-scenario   # replay: fresh containers, fresh actor state
```

Both commands print `Scenario PASSED` or `Scenario FAILED`, then each objective
as `met` or `unmet`. They exit 0 on success and 1 on failure. `--output` must be
empty or not yet exist.

The package directory contains:

| Path | Contents |
|---|---|
| `scenario.yaml`, `manifest.json` | The spec and the package format version. |
| `construction-inputs.json` | Resolved shared values. Replay reuses these and never regenerates them. |
| `actor-program.json` | Everything the actor is allowed to see. No components or secrets. |
| `construction.mmd`, `progression.mmd` | The two graphs. |
| `components/<id>/` | `artifact.json`, `deploy.sh`, `readiness.sh`. |
| `actions/` | Action templates. |
| `execution-report.json` | Written after each run: objectives, actions, evidence, errors. |
| `executed-procedures/` | The procedure each action ran. A retried action writes `<action>-attemptN.yaml`. One attempt that tried several passwords writes `<action>-candidateK.yaml`. |

### Replaying the checked-in packages

Replay writes its report into the package directory, so copy the package
first. Don't run it in `tests/fixtures/`:

```bash
cp -r tests/fixtures/packages/staff_policy_ssh_root_v1_21788da /tmp/root-pkg
uv run goe scenario test /tmp/root-pkg
```

## Adding a loot contract to an atom

1. Add a `loot:` block to the atom's frontmatter. The format is
   [the `loot:` contract (version 1)](architecture/atom_conversion_survey.md#the-loot-contract-version-1).
   Converted atoms such as `sqli_union` and `sudoers_no_passwd` are worked examples.
2. Add the atom to `CONVERTED` in `tests/test_atom_contract.py`. That test
   compiles a minimal scenario for every converted atom.
3. Check the contract with `uv run goe scenario atoms` and the fast tests above.

The `loot:` key is removed before the atom reaches any agent prompt, so adding
a contract does not change what is generated.

## Limitations

- **Atom-backed actions do not execute yet.** `mechanism: atom_acquire` has no
  acquisition procedure. An atom-backed scenario validates and exports, but
  `goe scenario run` fails at the first `atom_acquire` action.
- **Live atom builds are unverified.** As of 2026-12-12, the Architect's Bedrock
  call returned `content_filtered` on the account used for development. Builder
  paths are covered by stand-in builders in the fast tests.

## Troubleshooting

| Symptom | Cause |
|---|---|
| Docker tests fail at the attacker-image build with apt `returned a non-zero code: 100` | Usually disk space: check the build output for `You don't have enough free space`. Free about 10 GB. Failed builds leave exited containers (`docker ps -a`) that hold several GB. |
| `scenario error: building an atom component failed: …` | The Bedrock call failed, or was content-filtered, while building an atom component. |
| `scenario output directory must be empty` | Choose a new `--output` path. |
