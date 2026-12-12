# Proposal: loot formats for the unconverted atoms

Status: proposal only. Nothing here is implemented.

Twenty-one atoms have no loot contract because what they give an attacker doesn't
fit the existing formats (`text`, `rule`, `staff`, `credentials`, `ssh_access`,
`root_execution`). See the [conversion survey](atom_conversion_survey.md#conversion-status).
This proposes four formats and, for each, the code-side verifier that would
decide whether acquired output counts.

## Principles

- **A verifier is code, not a model.** A model-written procedure may produce
  output; only a verifier grants loot.
- **Shape is necessary, not sufficient.** Where a value can't prove itself, the
  verifier needs evidence that only the deployed world could have produced.
- **Fresh evidence per run.** Anything replayable (a printed string, a file
  left from an earlier run) must not satisfy a verifier. An actor-chosen nonce
  per attempt is the existing pattern (`root_execution`).
- **Builder answers stay out of actor state.** A verifier may compare against
  recorded construction values, but on the validator side, never by projecting
  them into the actor program.

## Formats

| Format | Kind | Scope | Value shape | Verifier | Unblocks |
|---|---|---|---|---|---|
| `service_access` | capability | system, plus `service` (object id) | `{system, service, principal \| null, protocol}` | The access must be exercised: an authenticated or unauthenticated request whose response contains a fresh value the actor wrote earlier in the same attempt. | `weak_service_password`, `database_expose`, `phpmyadmin_disable_auth`, `ftp_anon_upload`, `samba_insecure_share`, `cms_default_creds` |
| `code_execution` | capability | system, principal (the account the code runs as) | `{system, principal, uid, nonce, channel}` | Same pattern as `root_execution`: a fresh nonce produced by the target process, with the reported UID checked against the scoped principal's UID, read back over a channel the actor doesn't control. | `cmd_injection`, `ssti_jinja2`, `insecure_deserialization`, `file_upload_bypass`, `postgres_rce`, `redis_rce` |
| `web_session` | credential | system, principal (application user) | `{system, app, principal, token}` | Replay the token against an authenticated endpoint and confirm the application identifies the expected principal. Shape alone is never enough. | `sqli_tautology`, `xss_stored`, `xss_reflected`, `xss_admin_bot` |
| `ssh_key` | credential | system, principal | `{username, key}` | Like `credentials`: proves itself only by a later login, so no grant beyond shape. A key that fails to log in never yields SSH access. | `ssh_key_lateral` (also needs multi-system scenarios) |

Not covered by any format: `toctou_race_condition` (its effect is an
application state change, not something the attacker holds),
`python_path_hijack` (needs composition with another atom), and the primitives
`create_user` and `install_package`.

## Open questions

1. Should `root_execution` become `code_execution` scoped to `root`? That would
   unify the two proof protocols, but it changes a serialized format and so
   needs a version migration for existing packages.
2. Where does the verifier's evidence location come from for atoms? The cron
   template owns a root-only proof directory. Atom contracts would need an
   equivalent owned role, or a platform-provided location.
3. `service_access` needs a world-object reference in its scope. Today's `Scope`
   has only `system` and `principal`, so this is a model change.
4. Each format adds a branch to `validate_loot_value` and a compiler kind/format
   pair. Both must stay in sync with `atom_contract.FORMAT_KINDS`.

## Suggested order

`ssh_key` first: smallest change, no new evidence protocol. Then `service_access`,
which unblocks the most atoms (six). `code_execution` and `web_session` both need
an evidence protocol designed and reviewed before any code.
