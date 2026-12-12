# Atom survey for loot-model conversion

Status: read-only survey, no code changes. Purpose: decide how the existing
`atoms/` library becomes the vocabulary for loot-graph components and actions.

Scope read: all 37 atoms' frontmatter (24 in `atoms/`, 13 in
`atoms/web_vulnerabilities/`), `goe/construction_crew/atoms.py`, and the start of
`goe/planner/_atom_catalog.py`. Atom bodies were skimmed, not all read in full.
Other atom consumers (`pipeline.py`, `packager.py`, `eval/`, `retry/`) were not
audited.

## What an atom is today

Markdown with YAML frontmatter (`id`, `description`, `required_vars`, optional
`type`, `requires_service`, `requires_service_by`) and prose sections (Logic
Requirements, Common Patterns, Testing Guidance, sometimes Synthesis Guidance and
Edge Contract). They are instructions for an LLM builder in the entity-graph flow.

Already useful for the loot model:

- `required_vars` map naturally onto shared values / `consumes`.
- `requires_service` / `requires_service_by` already express a construction
  dependency on a service recipe.
- `_atom_catalog.py` already tries to say what the attacker gains
  (`_derive_capability`), but by keyword matching on prose. Declared loot metadata
  would replace that heuristic.
- Frontmatter is read with `yaml.safe_load` and `.get`, so extra optional keys
  are ignored by every parser (see the consumer audit below).

## Consumer audit: adding a `loot:` frontmatter key

| Consumer | How it uses atoms | Effect of a new `loot:` key |
|---|---|---|
| `construction_crew/atoms.py` (`_frontmatter`, `required_services`) | `safe_load` plus `.get` | None. |
| `planner/_atom_catalog.py` | `safe_load` plus `.get` | None. |
| `planner/_context.py` (`atom_list`) | `safe_load` plus `.get`, web atoms only | None. Would crash on an empty frontmatter block (`fm` is `None`), an existing issue. |
| `construction_crew/developer.py`, `attacker.py` | Named body sections only | None. |
| `construction_crew/architect.py` | Whole atom file, frontmatter included, in the LLM prompt | Would add the key to the prompt. Guarded: it now uses `load_atom_for_prompt`, which strips the `loot:` block and is byte-identical when there is none. |
| `packaging/packager.py`, `retry/diagnostician.py`, `retry/probes.py`, `eval/`, `chain_attacker.py` | Atom IDs only | None, provided IDs stay stable: `probes.py` matches ID substrings and `eval/golden.py` matches atom sets. |

Rules for conversion: keep all loot-model fields under the one `loot:` key,
leave existing keys untouched, never rename atoms, and never leave an empty
frontmatter block.

## Groups by what the attacker obtains

| Group | Atoms | Loot-model fit |
|---|---|---|
| Knowledge or credential leaks | `bash_history_leak`, `exposed_env_vars`, `sensitive_file`, `insecure_git_repo`, `weak_service_password`, `cms_default_creds`, `redis_replication_leak`, `sqli_union`, `sqli_blind`, `path_traversal_lfi`, `jwt_weak_secret` | Good: they yield credential/knowledge/artifact loot. Some need an existing foothold to read the file. |
| Open or unauthenticated service access | `redis_disable_auth`, `mongodb_disable_auth`, `database_expose`, `phpmyadmin_disable_auth`, `ftp_anon_upload`, `samba_insecure_share`, `sqli_tautology` | Good: network-reachable capability loot, no credentials needed. |
| Local privilege escalation | `cron_job_hijack`, `motd_command_injection`, `writable_systemd_service`, `python_path_hijack`, `set_suid`, `set_capability`, `sudoers_no_passwd` | Needs a scoped foothold capability and a run-as-principal action. `cron_job_hijack` already exists as a hand-written template. |
| Web foothold / code execution | `cmd_injection`, `ssti_jinja2`, `insecure_deserialization`, `file_upload_bypass`, `postgres_rce`, `xss_stored`, `xss_reflected`, `xss_admin_bot`, `toctou_race_condition` | Needs a generated web app; verification of "foothold gained" is the hard part. |
| Primitives, not vulnerabilities | `create_user`, `install_package` | Should be component plumbing, not loot-producing atoms. `account_setup` already covers `create_user`. |
| Lateral | `ssh_key_lateral` | Needs root on another system first; depends on multi-system support. |

## Gaps the conversion must close

1. **Acquisition mechanisms.** The loot executor can only act from the attacker
   container over HTTP or SSH login. Many atoms need "run a command as a
   principal and capture output". The SSH capability today records a
   successful login, not a shell.
2. **Verification.** Each atom needs a check, written in code, that the loot
   really came from the deployed misconfiguration. Prose Testing Guidance is not
   enough.
3. **Loot contract.** Atoms don't declare owned resources, scope or format. A
   conversion needs these declared, not inferred.
4. **Builder determinism.** Atoms assume an LLM builder. Packages already record
   component artifacts and replay them, so a model-built component can still
   replay deterministically once recorded.

## Data problems found

- `atoms/python_path_hijack.md` began with `x---`, so its frontmatter did not
  parse. Fixed in `a937d00`.
- Frontmatter is inconsistent: only some atoms have `type`, and
  `required_vars` entries are free text (for example `password (optional)`).

## Proposed pilot (five atoms, one per shape)

1. `sensitive_file` or `bash_history_leak`: a file leak that yields credential loot.
2. `redis_disable_auth`: open service access plus a service recipe dependency.
3. `sqli_union`: a web vulnerability yielding leaked credentials.
4. `sudoers_no_passwd` or `set_suid`: local privilege escalation from a foothold.
5. `cron_job_hijack`: already hand-built, so it serves as the reference
   for what conversion must reproduce.

## Decisions

- **Components are LLM-built from the atom.** The model builds the vulnerable
  component from the atom's Logic Requirements. Docker validation must pass, and
  the built artifact is recorded in the package so replay is deterministic and
  makes no new model calls.
- **Acquisition procedures are also LLM-written from the atom.** The attacker-side
  steps (a `Procedure`) come from the atom's Testing Guidance and Common Patterns,
  and must pass Docker validation before they are recorded.
- **Loot grants stay in code.** A small set of per-loot-format verifiers (for
  example credentials, file content, capability, root proof) decides whether
  output is valid loot. A model-written procedure can produce output but cannot
  decide that it counts.
- **Loot metadata goes in the existing atom frontmatter**, under one `loot:` key.

## The `loot:` contract (version 1)

Parsed and validated by `goe/scenario/atom_contract.py`
(`atom_loot_contract(atom_id)`). The scenario compiler does not consume it yet.
Worked example, from `atoms/sensitive_file.md`:

```yaml
loot:
  version: 1
  owns: {file: file}                  # role -> world object kind
  consumes: [file_path, file_content] # must be listed in required_vars
  yields:
    - id: file_contents
      kind: credential
      formats: [credentials]          # the scenario picks one per use
      source: file                    # which owned role the loot comes from
      requires:                       # loot the attacker needs first
        - {format: ssh_access, scope: system}
```

| Field | Meaning | Checked |
|---|---|---|
| `owns` | Resources the component creates, by role. | Kinds must be scenario `WorldObject` kinds. At least one. |
| `consumes` | Atom variables the component takes as shared values. | Each must be in `required_vars` (free-text entries match on their first word). |
| `yields[].kind`, `formats` | What the attacker can obtain. | Formats must be scenario loot formats and agree with the kind, using the compiler's own kind/format pairs. |
| `yields[].source` | The owned resource the loot is read from. | Must be an `owns` role. |
| `yields[].requires` | Loot held before acquisition, e.g. a foothold. | Format must exist. `scope: system` means any principal on that system; `principal` means one chosen in the scenario. |

Deliberately left out: how to build the component and how to acquire the loot.
An LLM writes both from the atom's prose; the contract is what code checks.

Pilot note: `sensitive_file` declares only the credential case. A file holding
free text would be a separate `knowledge`/`text` yield, because one yield has
one kind.

## Division of work

- Builder side (component): deploys the weakness.
- Attacker side (acquisition procedure): obtains the loot from it.
- Verifier (code): checks the loot is real before it is granted.

## Open questions

- Which loot formats need verifiers first? Existing ones cover credentials, rule,
  staff list, SSH access and root execution.
- How does a verifier check text or file loot it cannot validate by shape?
  Credentials prove themselves by a later login; free text may need a
  validator-side comparison with recorded construction values, kept out of
  actor state.
- How are model-written procedures repaired or rejected, and how are repairs and
  pass rates measured?
