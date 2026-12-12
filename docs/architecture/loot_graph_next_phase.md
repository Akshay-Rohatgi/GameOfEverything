# Next phase: complete the loot-based lab chain

Status: Steps 1-3 are done and verified. Step 4's acceptance matrix is covered by
the Step 3 Docker tests; remaining work is the final report/evidence export review
and the separate live Bedrock track.

This is an intentionally vulnerable cybersecurity lab. Build and test real
misconfigurations, attacker actions, and privilege boundaries inside the lab.
The next milestone is a repeatable exercise with two routes to credentials,
verified SSH access as `callie`, and writable-cron escalation to root.

## Starting checkpoint

| Area | Current evidence |
|---|---|
| Scenario runtime | `8c0eeea`: versioned YAML, construction/progression graphs, deterministic component builds, accumulating loot, and package replay. |
| Model integration | `a99baba`: Sonnet 5.5 defaults, Haiku 5.5 for OS assignment/evaluation, optional Opus 5.5 overrides, and updated Converse handling. |
| Scenario tests | 55 unit tests and five Docker acceptance tests passed. |
| Latest verification | Fast suite: 533 passed with `-m "not docker and not llm"` and no AWS credentials. Docker: 9 passed in `tests/test_scenario_docker.py`; 9 passed together in `tests/test_scenario_root_docker.py` (21m47s), and the three-fresh-execution replay test passed on two further separate runs. |
| Regression suite (at the original checkpoint) | 475 passed; 14 existing failures reach Bedrock without credentials. These failures also occur on the original committed baseline. |
| Live model validation | Not yet performed; model request/response compatibility has been tested with mocks. |

The current fixture ends at SSH authentication. It has no cron component, root
objective, or separately deployed alternative credential source. Equivalent
loot and OR requirements have unit coverage, but the deployed alternative route
still needs to be demonstrated.

## Delivery order

| Step | Deliverable | Acceptance gate |
|---|---|---|
| 1 | Repair the existing fast-test boundaries. | Done (`83d2801`): the full fast suite passes without AWS credentials or real model calls. |
| 2 | Add an independently deployed credential source and input-aware retries. | Done: either discovery route can lead to SSH; late-arriving valid credentials recover from an earlier failed authentication. |
| 3 | Add a real writable-cron component and escalation action. | An attacker operating as `callie` causes the lab's root cron job to execute and produces verified root evidence. |
| 4 | Complete packaging, replay, and failure acceptance tests. | Covered by the Step 3 Docker tests (both routes, negative controls, replay across three fresh executions). Evidence export reviewed; see below. Both routes reach root in fresh runs and replay; missing permissions, stopped services, and stale evidence cannot satisfy the objective. |

Live Bedrock verification is a separate track once AWS credentials are available.
It does not block deterministic lab development.

## 1. Restore a reliable fast suite

Fix the test boundaries in `tests/test_orchestrator.py`,
`tests/test_packaging.py`, and `tests/test_phase4.py`. Their packaging/chain tests
currently invoke the real script grader despite running without the `llm` marker.
Provide deterministic grader doubles in those tests while retaining focused
tests of the grader itself.

Run `pytest -m "not docker and not llm"` without AWS credentials and verify that
no unmocked Bedrock request is made. Keep actual inference tests under `llm`.

Proposed commit: `test: isolate fast packaging tests from Bedrock`.

## 2. Prove a second deployed credential route

Add a registered `credential_document` component that serves a deliberately
exposed credential document over HTTP. It owns its document and service, uses a
declared port, and consumes the same authoritative account username/password
values used by account construction. Add a matching acquisition mechanism that
parses the live HTTP response into credential loot.

Preserve the existing policy-and-staff route and its AND requirement. The new
document grants equivalent credential loot, so the SSH action depends on the
acquired capability/value rather than a particular producer ID. Extend compiler
checks for resource ownership, scopes, bindings, and service-port conflicts.

The executor currently attempts each action once and retains the first acquired
value for an equivalent loot identity. A later credential producer would
therefore fail to recover from an earlier unsuccessful login. Address this as
part of the alternative-route work:

- Merge distinct credential candidates from successful producers and retain
  acquisition provenance for each contribution.
- Track failed authentication attempts against the credential inputs actually
  tried. New acquired credentials may enable another attempt.
- Keep retries bounded: unchanged inputs do not trigger another attempt, and
  already-successful actions do not repeatedly grant rewards.
- Limit merging to the supported credential contract; define separate behavior
  before attempting to merge arbitrary conflicting knowledge values.

Add Docker cases for the original route alone, the alternative route alone,
both routes, and both routes unavailable. Test a valid credential arriving after
an earlier bad candidate, with action ordering chosen to exercise that case.
Verify that neither builder values nor installed passwords enter actor state
before successful acquisition.

Delivered as `feat(scenario): add a deployed alternative credential route`:
a `credential_document` component/mechanism, merge-and-retry semantics in the
executor (`_merge_credentials`, input-signature-gated reattempts in
`execute_progression`), distinct `executed-procedures/` attempt filenames, the
`staff_policy_or_credential.yaml` fixture, fast tests for both routes alone,
together, unavailable, missing-clue recovery, and late-credential recovery
from a failed login, plus a Docker test exercising the alternative route with
real HTTP and SSH.

Completed as a follow-up: `AcquiredLoot.contributions` records every producer
that contributed merged credentials (`evidence` remains the first). Docker
cases now cover both routes together, both routes unavailable, and recovery
from a real failed SSH login once the alternative credentials arrive, with
distinct `authenticate_callie-attempt2.yaml` evidence. Builder passwords are
asserted absent from the actor projection and every inventory entry carries
acquisition evidence.

## 3. Complete SSH-to-root escalation

Add a registered writable-cron component. It depends on the existing account,
owns its script and cron configuration, and installs/starts an actual cron daemon
inside the Ubuntu target. The root job invokes a script deliberately writable
by `callie`; readiness verifies the daemon, schedule, and intended permissions.

Extend the resource and loot contracts only as needed to describe the script,
job, proof location, and scoped root-execution capability. Project public
resource paths into the actor program without projecting construction secrets.

The current SSH capability records a successful login; it is not a persistent
shell. The escalation action must require both that scoped capability and
acquired credential loot, then reconnect over SSH as `callie`. Use acquired
credentials for the connection. Actor operations must run through that SSH
connection; Docker execution as root is only a construction/test facility.

The actor replaces the writable script and waits for the real root cron job.
For root evidence, use a fresh actor-generated nonce and an output file in a
root-owned directory that `callie` cannot write. Verify matching output, UID 0,
root file ownership, and the protected parent directory before granting root
loot. A printed `root` string or a file writable by `callie` is insufficient.

Use bounded polling long enough for the configured cron schedule. Report
authentication, script-write, scheduler, and proof-validation failures
separately. Avoid fixed sleeps as a substitute for readiness.

Proposed commits:

- `feat(scenario): construct a writable root cron lab component`
- `feat(scenario): verify cron escalation through acquired SSH access`

## 4. Acceptance, replay, and evidence

Add `staff_policy_ssh_root.yaml`, preserving `staff_policy_ssh.yaml` as the small
SSH regression case. The new fixture ends at a required root-execution objective
and exposes both intended credential routes.

| Case | Expected result |
|---|---|
| Policy and directory available; alternative document unavailable | Derive credentials, authenticate, and reach root. |
| One discovery clue unavailable; alternative document available | Acquire credentials from the alternative and reach root. |
| Bad credentials acquired before valid alternative credentials | Failed authentication is recorded; new inputs allow recovery. |
| Both credential routes unavailable | No verified SSH or root capability. |
| SSH available; cron script not writable by `callie` | SSH objective evidence exists; root objective remains unmet. |
| Cron stopped or configured to run as the wrong user | Root objective remains unmet within the polling deadline. |
| Forged or stale proof | No root reward. |
| Replayed package | Fresh containers, inventory, nonce, and acquisitions; recorded construction values remain consistent. |

Export reviewable procedures and resource contracts, construction inputs,
component artifacts, graphs, and per-attempt evidence. Reports must preserve
failed attempts followed by successful alternative-route recovery. Give executed
procedure files distinct attempt names: the current `<action>.yaml` filename
would overwrite earlier attempts when authentication is retried.

Run the full fast suite and the scenario Docker suite. Repeat the complete root
route across three fresh executions, including package replay. Verify teardown
after success and each failure case.

Keep current version-1 fixtures and packages readable. If a serialized contract
must change incompatibly, add an explicit version migration rather than silently
reinterpreting recorded packages.

Proposed commit: `test(scenario): validate alternative routes and root replay`.

### Evidence export review (done)

`tests/test_scenario_evidence.py` pins what a package records when a login
fails and later recovers: the report keeps every attempt in order with its
failure reason, each attempt has its own `executed-procedures/` file, and merged
credentials name every producer. Version-1 packages exported by earlier code
(`8c0eeea`, `21788da`) still load, and replay is covered by
`tests/test_scenario_compat.py`.

Known limitations, not yet addressed:

- *Fixed:* when one SSH attempt tries several passwords, each procedure is kept
  (`ActionOutcome.tried_procedures`, exported as `<attempt>-candidate<N>.yaml`).
  The main `<attempt>.yaml` is still the last one, as before.
- *Fixed:* a retry no longer repeats a password the server rejected.
  `ActorState.failed_logins` records rejected passwords per system and
  principal. Only a definite refusal counts (sshpass exit 5, or ssh exit 255 with
  `Permission denied (`); connection errors and timeouts stay retryable.
- Executed procedures contain the acquired passwords in plaintext, as do the
  construction inputs. This is expected for a lab package, but packages should
  not be published as-is.

## Separate track: live model verification

With AWS credentials, make bounded text and structured-output calls using the
configured Sonnet and Haiku profiles. Verify returned text, JSON parsing,
reasoning handling, token usage, and real service errors. Exercise Opus when it
is enabled through a role override.

Then build one existing small entity fixture through the agentic workflow and
Docker validation. Capture model IDs, token counts, repairs, and the final
outcome. Keep these tests explicitly opt-in under `llm`; deterministic scenario
runs continue to make no model calls.

## Phase exit

The phase is complete when the offline suite is green, either deployed
credential route can reach the same root objective, recovery works when valid
credentials arrive late, negative controls fail for the expected reason, and
fresh-package replay reproduces the chain without stale actor evidence.

After that evidence is established, plan bounded natural-language generation
of supported scenario definitions. Additional operating systems, multiple
actors, expiring/consumed loot, live-container checkpoints, and scenario AWS
deployment remain later work.
