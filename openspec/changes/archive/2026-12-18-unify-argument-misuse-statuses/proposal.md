# Proposal

## Why

Audit S1-4 (2026-12-11, confirmed by code inspection) found the server
speaking two refusal protocols. Business refusals return a `{status,
reason}` dict — the convention documented per capability and in
query-conventions — but argument misuse raises a bare `ValueError` from
inside the handler: out-of-domain `offset`/`limit` (15 copy-pasted
`_require_page` validators, 20 call sites), invalid read-window
`mode`/`lines`/`start_line` (4 inline validators), `create_path`'s `kind`,
`edit_file`'s payload exclusivity, `chown_path`'s missing owner/group, and
malformed profile names.

The second channel is worse than "undocumented". Verified empirically
against the pinned SDK 2.3.0 (probes run against the `.venv` server, not
assumed): the SDK wraps any non-`ToolError` exception in
`UnexpectedToolError`, so the client receives `is_error=True` with the
opaque text `Error executing tool <name>` — the reason never reaches the
LLM — and the server logs a full traceback at ERROR for plain caller
misuse. That violates «Tool output hides nothing» directly and misclassifies
misuse as a crash. The SDK's `ToolError` channel is used zero times in
`src/`; the `_require_page` docstrings' intent («reported as a tool error»)
is not achieved — a bare `ValueError` lands on the crash path, not the
anticipated-failure path.

The project's newest precedent already decided this question:
`add-history-time-filter` design decision 7 rejected "ValueError-style tool
error" in favour of the `invalid_time` status, «so clients and tours can
exercise it». The ValueError validators are legacy contradicting that
decision, and `unify-install-tools` cites `_require_page` as the validation
precedent — the pattern is self-perpetuating. This change retires the second
channel: one refusal protocol, statuses with reasons, for every
caller-controllable failure.

## What Changes

- **New shared convention (query-conventions):** argument misuse — value
  ranges, enum domains, mutually exclusive parameters — is refused with a
  `{status, reason}` status, never surfaced to the client as an exception.
  One status per validator family, the reason naming the offending argument
  (the `invalid_time`/`invalid_owner` precedent). The existing grammar
  statuses (`invalid_atom`, `invalid_pattern`, `invalid_flag`) already cover
  grammar validation consistently; the ValueError family is the distinct
  ranges/enums/exclusivity set that never had statuses.
- **New shared statuses:** `invalid_page` for the pagination domain
  (`offset` ≥ 0, `limit` ≥ 1 — 20 call sites across 15 modules) and
  `invalid_chunk` for the read-window domain (`mode`/`lines`/`start_line` —
  4 tools). The 15+4 copy-pasted validators converge onto two shared
  helpers; the drift is demonstrated: session_history's chunk copy lacks the
  `start_line` ≥ 1 check the other three have.
- **filesystem-tools status set extended:** `invalid_kind` (`create_path`'s
  `kind`) and `invalid_payload` (`edit_file`'s content/replacements
  exclusivity and replacement shape). `chown_path`'s "owner and/or a group"
  refusal reuses the existing `invalid_owner` — no new token.
- **profiles:** a malformed profile argument (empty, absolute, `..`
  component, inline qualification conflicting with the `repository`
  parameter, malformed inline qualification) refuses with `invalid_profile`
  from `describe_profile` and `set_profile`. The docs already promise
  «refused»; today it crashes opaquely.
- **BREAKING (wire behaviour on misuse paths):** the response to argument
  misuse changes from `is_error=True` plus opaque text to an ordinary
  refusal payload carrying a status and a reason. The conversion changes the
  mechanism, not the check order: each refusal fires where its validator
  sits today (the design records why no reordering happens).
- **The residual `is_error` channel is documented, not removed:** argument
  *type* failures caught by the SDK's pydantic schema validation before the
  handler runs, and unexpected server faults — which stay crashes with
  tracebacks, because hiding a bug would hide output. The convention is
  bounded: caller-controllable input never raises; `ToolError` stays unused.
- **Excluded, and the exclusion documented:** ValueErrors that are not
  client-visible — host_info parsers (caught into warnings),
  `get_architecture` (caught into `architecture_undetermined`, the
  conversion precedent), startup configuration (auth token, log level), and
  internal invariants (`path_protection`'s unknown operation).
- This change introduces **spec-level behaviour** (a new query-conventions
  requirement, extended status sets, new refusal scenarios) — it is not
  `skip_specs`.

## Capabilities

### New Capabilities

(None — the change modifies a shared convention and existing capability
status sets.)

### Modified Capabilities

- `query-conventions`: new requirement — argument misuse refuses with a
  status and reason, never as an exception; defines the shared `invalid_page`
  and `invalid_chunk` domains («one shared convention defined here, not
  restated per tool» — the sync-guard precedent); orders argument refusals
  after the session gate and the sync guard; documents the residual
  SDK schema-validation channel.
- `filesystem-tools`: «Failures carry a classified status and a reason» —
  the fixed set gains `invalid_kind` and `invalid_payload`, and acknowledges
  the shared `invalid_chunk` beside `sync_in_progress`; new refusal
  scenarios for `create_path`'s kind and `edit_file`'s payload.
- `profiles`: malformed profile arguments refuse with `invalid_profile` in
  `describe_profile` and `set_profile` — the docs' «refused» promise becomes
  observable behaviour; today they raise `ValueError`.

Pagination-only capabilities (package-search, package-files, news,
repositories, use-flags, package-sets, package-history, package-depclean,
package-removal, config-file-updates, session-history, package-documentation,
url-fetch) need no delta: none of their requirements describes
pagination-misuse behaviour today, and the shared convention governs once.

## Impact

- **Code:** ~32 conversion sites across 16 tool modules (20 `_require_page`
  call sites, 4 read-window validators, 4 filesystem one-off checks, 4
  profile-name raises); two new shared helper modules; `fs_status.py` gains
  two members; the profiles status enums gain one each. No tool is added,
  renamed, or removed.
- **Tests:** the tool-facing `pytest.raises(ValueError)` assertions
  (77 across 26 unit files, minus the startup/invariant ones) are rewritten
  as status assertions; new unit tests cover the shared helpers, independent
  of Gentoo and Portage per the project rule. `tests/prompts/` gets a review
  pass — the response contract changes (rules.tasks).
- **Docs:** `docs/query-conventions.md` (new section; the «a negative value
  is a tool error, not a repair» line is rewritten); the status tables of
  `docs/filesystem-tools.md`, `docs/profiles.md`, and ~10 capability pages;
  handler docstrings' `Statuses:` lists — the docstring is the client-facing
  contract. `make doc` strict.
- **Affected conventions:** *logging* — misuse no longer logs ERROR
  tracebacks; a refusal becomes an ordinary result, traced by the existing
  middleware (the INFO call line, the DEBUG payload) and, for filesystem
  mutations, by the existing INFO audit line via `_finish` — where
  `invalid_path` refusals are logged today; the refusals simply reach it
  now. No new logging code; ADR 0002/0018 unchanged. *query-conventions* —
  the new shared requirement. Untouched: Portage access, packaging,
  deployment, secrets.
- **Dependencies:** none. The SDK stays at 2.3.0.
- **Environment constraint (verified, not assumed):** SDK 2.3.0 wraps a
  non-`ToolError` handler exception in `UnexpectedToolError` — the client
  receives the opaque `Error executing tool <name>`, the original message
  stays server-side, and the traceback is logged at ERROR. Verified by
  running the pinned `.venv` server at both the `call_tool` and the
  wire-handler level. The audit's «bare `str(exc)` reaches the client»
  claim is disproved: the channel is opaque, violating «hides nothing» more
  severely than the audit stated.
- **No ADR:** a contract-level convention recorded in query-conventions
  (precedent: `standardize-status-tools` — the status-contract change that
  deliberately carried no ADR).