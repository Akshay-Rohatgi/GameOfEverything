# Scenario staff_policy_ssh_root

Replay with `goe scenario test <this-directory>`.

`scenario.yaml` is the versioned definition. `construction-inputs.json` records values for construction and replay. `components/` contains the rendered artifacts, deployment scripts, and readiness checks. `actor-program.json` contains only public topology and progression definitions. `actions/` contains procedure templates and registered local transform bindings. Runtime SSH passwords are taken from acquired credential candidates. `construction.mmd` and `progression.mmd` are derived Mermaid graphs. `execution-report.json` records objective results and acquisition evidence.

Every replay uses fresh containers and actor inventory. No model calls are made.
