# Scenario architecture (current state)

How `goe/scenario/` is structured today. For motivation and planned work, see
[the loot graph plan](loot_graph_plan.md), [the next phase](loot_graph_next_phase.md)
and [the atom conversion survey](atom_conversion_survey.md).

The scenario workflow is separate from `goe run`. It starts from a versioned
YAML file, not a natural-language request.

## Pipeline

```
YAML spec -> compile -> resolve values -> build components -> export package
                                                                    |
            report + evidence <- execute progression <- deploy to Docker
                                          ^
                                actor program (projection)
```

| Stage | Code | What it does |
|---|---|---|
| Spec | `models.py` | Strict `ScenarioSpec`: systems, world objects, shared values, components, loot, actions, initial inventory, objectives. Unknown keys fail. |
| Compile | `compiler.py` (`compile_scenario`) | Validates references, scopes, ownership, ports, bindings and mechanism contracts; derives the construction and progression graphs; rejects unreachable required objectives. No side effects. |
| Resolve | `construction.py` (`resolve_inputs`) | Resolves shared values once, in dependency order. On replay it checks recorded values instead of regenerating them. |
| Build | `construction.py` (`build_components`), `atom_builder.py` | Renders registered templates deterministically. Atom components are built by the LLM construction crew. |
| Package | `package.py` | Exports the spec, construction inputs, component artifacts, graphs and action templates; deploys, executes, reports and tears down; reloads packages for replay. |
| Actor boundary | `compiler.py` (`actor_program`) | The attacker sees only public endpoints and paths, loot and action definitions, and objectives. Never components, shared values or resolved secrets. |
| Progression | `actor.py` (`execute_progression`) | Runs enabled actions, grants loot only after verified output, merges equivalent credential loot with provenance, and retries an action only when its bound inputs change. |

## Two graphs from one spec

| Graph | Nodes | An arrow means |
|---|---|---|
| Construction | Shared values and components | The source must exist before the destination is built. A DAG. |
| Progression | Loot, actions, AND/OR gates, objectives | Loot enables an action; an action may yield loot. |

Loot is matched by a producer-independent key (kind, identity, system,
principal), so any equivalent producer satisfies a requirement.

## Vocabulary

Two kinds of components and actions exist:

| | Registered | Atom-backed |
|---|---|---|
| Component | `template: staff_portal`, `account_setup`, `ssh_configuration`, `credential_document`, `writable_cron` | `template: atom`, `atom: <id>`, `runtime: system \| flask \| express \| apache_php` |
| Built by | Deterministic code in `construction.py` | Architect and Developer agents, once, at export |
| Action | `read_policy`, `download_staff`, `format_passwords`, `ssh_authenticate`, `read_credential_document`, `cron_escalate` | `mechanism: atom_acquire`, `atom_yield: <id>` |
| Checked against | Hard-coded rules in `COMPONENTS` and `MECHANISMS` | The atom's `loot:` contract (`atom_contract.py`) |
| Runs today | Yes | No: no acquisition procedure exists yet |

An atom contract declares owned roles, consumed variables (including
contract-only `inputs`), yields with kind, formats, source role, principal
scope, prerequisites, and optional `when` conditions on bound values.

## Packages and replay

A package is self-contained. Replay loads the recorded construction inputs and
component artifacts and deploys them into fresh containers with fresh actor state.
It never calls a model or regenerates a secret. Version-1 packages exported by
earlier code still load (`tests/test_scenario_compat.py`).

## Tests

Commands, prerequisites and troubleshooting: [testing the loot-graph scenario model](../scenario_testing.md).

| Suite | Scope |
|---|---|
| `test_scenario.py`, `test_scenario_atoms.py`, `test_atom_contract.py`, `test_scenario_evidence.py`, `test_scenario_compat.py`, `test_scenario_root.py` | Fast: simulated environment or stand-in builder, no Docker, no models. |
| `test_scenario_docker.py`, `test_scenario_root_docker.py` | Real Docker range: both credential routes, root escalation, negative controls, replay, cleanup. |
