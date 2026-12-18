# Design

## Context

See `proposal.md` — Why. The facts below were verified against the pinned
environment (`.venv`, mcp 2.3.0), not assumed:

- **SDK behaviour.** `MCPServer.call_tool` → `Tool.run` wraps every
  non-`ToolError`/`MCPError`/`ResourceError` exception in
  `UnexpectedToolError(f"Error executing tool {name}")`; the wire handler
  returns `is_error=True` with that opaque text and logs the original
  traceback at ERROR. A deliberately raised `ToolError` keeps its message
  (`Error executing tool <name>: <msg>`, INFO log). Probes ran the pinned
  server at both levels. `ToolError` appears zero times in `src/`.
- **Inventory of the ValueError channel.** 15 copy-pasted `_require_page`
  definitions (20 call sites) across 15 modules; 4 inline read-window
  validators (`mode`/`lines`/`start_line`) in `file_tools.read_file`,
  `session_history`, `package_documentation`, `url_fetch`; 4 filesystem
  one-offs (`create_path` kind, `edit_file` exclusivity, `edit_file`
  replacement shape, `chown_path` missing owner/group); 4 raises inside
  `profiles._resolve_target`. Excluded (never client-visible): host_info
  parsers (caught into warnings), `portage_read.get_architecture` (caught
  into `architecture_undetermined` — the existing conversion precedent),
  startup config (`auth`, `logging_setup`), and `path_protection`'s unknown
  -operation invariant (the operation comes from handler code, not the
  client).
- **Existing in-process refusal mechanics.** Three, all client-invisible:
  `FsInputError(status, reason)` raised and caught inside handlers
  (`fs_inputs.py`); rejection-tuple returns (`profiles._resolve_target`
  returns `(target, (status, reason))`; `sync_guard.guard_response()`
  returns a minimal `{"status", "reason"}` dict). Response shapes for
  refusals come in two styles: minimal `{status, reason}` (the sync guard,
  `plan_removal`'s `invalid_target`/`invalid_atom`, with the offending
  argument echoed) and tool-built full shapes (package_files: «every key
  present for every status»).
- **Gate order.** ADR 0032: «the session gate first, then the sync guard,
  then the tool's own gates». The session-gate-boundary audit (2026-12-18)
  examined every gated tool and left `plan_removal`'s argument-validation-
  before-gate placement untouched, while `file_tools` validates after the
  gate — the project's revealed reading is that argument validation is not
  a «guard», so its placement is unconstrained.

## Goals / Non-Goals

**Goals:**

- No `ValueError` for caller-controllable input reaches the client: every
  argument-misuse refusal becomes a `{status, reason}` payload through the
  tool's existing response mechanics.
- The 15+4 copy-pasted validators converge onto two shared helpers — one
  source for the pagination and read-window domains, with the demonstrated
  drift fixed (see D6).
- The new status vocabulary is defined once (shared tokens in
  query-conventions, capability tokens in the capability's own set) and
  written into the client-facing contract: handler docstrings and docs.
- The residual `is_error` surface is bounded and documented: SDK schema
  (type) failures and genuine server faults only.

**Non-Goals:**

- No reordering of existing checks. The conversion changes the mechanism
  (raise → return), not the placement (D5).
- No touch on the excluded ValueErrors (Context, inventory).
- No `ToolError` adoption, no SDK-level error handling, no change to the
  pydantic schema layer (D7).
- No renames of existing statuses; no tool added, renamed, or removed; no
  README tools-section task.
- No ADR: a contract-level convention recorded in query-conventions
  (precedent: `standardize-status-tools` — «the decisions below are
  contract-level conventions recorded in query-conventions, not load-bearing
  environment or architecture choices»). The protocol boundary (D7) changes
  no deployment, environment, or Portage surface; contrast ADRs
  0001–0005, 0018, 0021.

## Decisions

**D1 — Status vocabulary: five new tokens, one per validator family; the
reason names the offending argument.** The `invalid_time` precedent
(add-history-time-filter decision 7: «`invalid_atom` already covers two
distinct refusal causes in one status; the reason carries the detail») and
`invalid_owner` (which `resolve_group` already raises for group errors)
establish one-status-per-family; per-parameter tokens would be vocabulary
bloat for one convention.

- Shared (query-conventions): **`invalid_page`** — the pagination domain
  (`offset` ≥ 0, `limit` ≥ 1). Named by the domain noun, like `invalid_time`
  for the window; alternatives rejected: `invalid_offset`+`invalid_limit`
  (two tokens, one convention), `invalid_pagination` (names the mechanism,
  not the input).
- Shared (query-conventions): **`invalid_chunk`** — the read-window domain
  (`mode` ∈ full/head/tail/range, `lines` ≥ 1, `start_line` required in
  range mode and ≥ 1, excluded otherwise). The docs already call these
  «chunks» (url-fetch: «the 1-based line a range chunk starts at»;
  filesystem-tools: «the first chunk»; «bounded chunk read»). Alternatives
  rejected: `invalid_mode` — collides with `FsStatus.INVALID_MODE` (octal
  permissions) inside the same capability, and the filesystem set is
  spec-fixed and enumerated in one table; `invalid_read_mode` — names one of
  three parameters; per-parameter trio — bloat.
- filesystem-tools set: **`invalid_kind`** (`create_path`), **`invalid_payload`**
  (`edit_file`'s exclusivity and replacement shape — one token for the
  payload family, the reason naming which check failed).
- profiles: **`invalid_profile`** — a malformed profile argument (empty,
  absolute, `..` component, inline qualification conflicting with the
  `repository` parameter, malformed inline qualification). Distinct from the
  existing `profile_not_found` (well-formed name, no match) and
  `invalid_target` (well-formed, not declared).
- Reuse, no new token: `chown_path`'s «needs an owner and/or a group»
  reports **`invalid_owner`** — the ownership-parameter family already owns
  that token (`resolve_group` → `INVALID_OWNER`).

Status-string ownership follows the `sync_state.py` precedent (the shared
`sync_in_progress` string lives in one module, «the two carry the same
string by construction»): the shared tokens live in the new `query_args`
module (D3); `invalid_kind`/`invalid_payload` join `FsStatus`;
`invalid_profile` joins `DescribeStatus` and `SetStatus`.

**D2 — Mechanism: follow each module's established refusal mechanics; do
not invent a fourth.**

- The shared validators **return** a rejection:
  `require_page(offset, limit) -> tuple[str, str] | None` and
  `require_read_window(mode, lines, start_line) -> tuple[str, str] | None`
  — `(status, reason)` or `None`. The codebase's guard style is
  return-based (`sync_state.guard_response`, `_resolve_target`'s rejection
  tuple), and the audit's diagnosis is exceptions-as-protocol: new
  cross-cutting code must not grow an exception surface where a return
  suffices. Alternative rejected: a shared typed `ArgumentMisuse` exception
  caught at 20+ sites — one more exception class, zero benefit over a
  return.
- The filesystem one-offs **extend `FsInputError`**: `FsStatus` gains
  `INVALID_KIND`/`INVALID_PAYLOAD`; `fs_inputs` grows the checks (or the
  handlers raise `FsInputError` inline, as `chown_path`'s existing
  owner/group resolution already does); handlers' existing
  `except FsInputError` shapes the response. Rationale: the module-local
  mechanism is established and the catch sites exist. The refusal then
  flows through `_finish`, so these filesystem refusals join the existing
  INFO audit line («filesystem mutation X on Y: status») where
  `invalid_path` refusals are logged today — they crashed before reaching
  it — while the session journal stays success-only. No new logging code.
- `profiles._resolve_target`'s four raises **become rejection-tuple
  returns** — the function already returns `(None, (status, reason))` for
  expected refusals and both handlers already shape them. Zero new
  machinery.

**D3 — One new shared module, `query_args.py`, sources the pagination and
read-window domains.** The 15+4 copies have demonstrable drift:
session_history's chunk validator lacks the `start_line` ≥ 1 check the other
three have, and its «belongs to range mode only» wording differs from the
majority's «applies to range mode only; got X with mode Y». One module
mirrors query-conventions' «one shared convention defined here, not restated
per tool» (the sync-guard precedent). Alternatives rejected: keep per-module
copies converted in place (preserves the drift, 19 copies of one domain);
two modules (`pagination.py` + `read_window.py`) — fragmentation for two
small functions. The module owns the shared status strings (D1) and the
converged reason wording (D6).

**D4 — Refusal response shape: the tool's existing refusal convention;
default minimal.** A refused call performed no work, and the project's
dominant refusal style is the minimal payload: `guard_response()` returns
`{"status", "reason"}` verbatim to every list tool, and `plan_removal`
returns minimal dicts echoing the offending argument. Default:
`{"status", "reason"}` (+ the offending argument echoed where the tool's
existing refusals echo theirs). Tools whose responses are built full-shape
by one builder for every status (package_files: «every key present for
every status») emit the refusal through that builder with an empty page —
per-tool consistency wins over a global uniformity that would fabricate
result sets for calls that never ran. The existing ValueError texts are
already LLM-readable («offset must be at least 0, got -1») and become the
reason strings, normalized by the shared helpers.

**D5 — Placement: each refusal fires where its validator sits today; no
reordering.** ADR 0032's one order governs *guards* (session → sync → the
tool's own gates); the exhaustive session-gate-boundary audit left
`plan_removal`'s validation-before-gate placement untouched while
`file_tools` validates after the gate — argument validation is not treated
as a guard, so placement is unconstrained and preserving it keeps the diff
mechanical. A compound call (misuse + no session) therefore keeps the
tool's existing precedence: `plan_removal`-style tools report
`invalid_page` first, `file_tools`-style report `no_active_session` first.
Alternative rejected: normalize every argument refusal after session+sync —
that would invent an ordering rule the project has not adopted, reorder
checks unrelated to the audit (plan_removal's atom validation), and widen
the behaviour-change surface beyond the finding. If the team later rules
argument validation to be «the tool's own gates», a follow-up change can
normalize; see Open Questions.

**D6 — Read-window convergence normalises one behaviour.** Sharing
`require_read_window` gives session_history's `get_session_comment` the
`start_line` ≥ 1 check it lacks: a range read with `start_line=0` refuses
`invalid_chunk` instead of reading from an unspecified line. The other
three tools already refuse; the convergence aligns the fourth with them and
with the documented contract («1-based `start_line`»). Reason wording
converges on the majority variant (three of four copies), which echoes the
received values — nothing hidden.

**D7 — The residual `is_error` surface is bounded and documented, not
removed.** Three layers remain, by design: (1) argument *type* failures
(`limit="abc"`) are caught by the SDK's pydantic schema validation before
the handler runs and surface as `is_error` with the schema message —
SDK-managed, cannot carry a project status, and the tool schema stays
self-documenting; (2) unexpected server faults stay crashes — the ERROR
traceback is correct for a bug, and turning bugs into statuses would hide
output in the other direction; (3) `ToolError` stays unused — statuses
carry refusals in-process, so the SDK's anticipated-failure channel has no
caller. The convention text in query-conventions states the boundary:
caller-controllable value misuse refuses with a status; type errors report
through the SDK schema layer; faults crash loudly. Alternative rejected:
loosen the parameter annotations to move type failures into handlers —
loses the JSON-schema self-documentation clients see, adds handler code,
no client benefit.

**D8 — Tests assert handler results; the wire property follows from the
SDK's verified code.** The 77 `pytest.raises(ValueError)` assertions
across 26 unit files are rewritten as status assertions for the tool-facing
sites (the startup/invariant files — `test_server`, `test_path_protection`,
`test_portage_read`'s adapter-level architecture check — keep theirs).
New direct unit tests cover `query_args`' domains at the boundaries
(independent of Gentoo and Portage per the project rule — misuse paths read
no tree and touch no host state, so the QEMU stand adds nothing here). A
meta-test grepping tool modules for `raise ValueError` is rejected: it
false-positives on the internal host_info parsers, which legitimately raise
and catch. The client-visible property (a returned dict, never `is_error`)
is the handler's return-vs-raise behaviour plus the SDK code verified in
Context — per-handler assertions are the coverage.

**D9 — The client-facing contract changes with the behaviour.** Every
affected handler docstring's `Statuses:` list gains its new tokens (the
docstring is the MCP description by construction — the session-gate-
boundary change's decision 8 precedent); the docs' status tables follow
(query-conventions, filesystem-tools, profiles, and the ~10 capability
pages); `docs/query-conventions.md` gains the shared-convention section and
its «a negative value is a tool error, not a repair» line is rewritten into
status language. `tests/prompts/` gets a review pass — the response
contract changes (rules.tasks); no tool is added or renamed, so no README
tools-section regeneration.

## Risks / Trade-offs

- [Wide mechanical diff: ~32 sites, 26 test files] → the shared helpers
  shrink each call site to a three-line early return; every converted site
  already has a test pinning its behaviour, so the rewrite is assertion
  shape, not new coverage.
- [New status tokens are BREAKING for clients that branch on `is_error`] →
  the old branch carried no information (opaque text); the proposal marks
  BREAKING, and docstrings/docs land in the same change.
- [session_history `start_line=0` changes behaviour (D6)] → the old path
  read from an unspecified line; the new refusal matches the other three
  tools and the documented 1-based contract.
- [Compound-misuse precedence stays tool-dependent (D5)] → pre-existing
  placements, unchanged by this change; both refusals are truthful; the
  normalisation question is parked in Open Questions rather than smuggled
  into a protocol fix.
- [Minimal refusal payloads omit the pagination keys (D4)] → the shipped
  `sync_in_progress` refusal already proves clients handle the minimal form
  on list tools; full-shape tools keep their builder's consistency.
- [The pydantic type layer remains `is_error` (D7)] → documented boundary;
  type failures are a minority of misuse and SDK-managed by construction.

## Migration Plan

Stateless daemon: no data, config, or journal migration. Shipping the new
version changes the misuse-path responses (the BREAKING marker); rollback is
a version revert with no state to unwind.

## Open Questions

- Whether ADR 0032's «the tool's own gates» should be amended to classify
  argument validation explicitly — a follow-up spec question if the team
  wants D5's tool-dependent precedence normalised. It does not block this
  change: the audit is about the channel, not the order.