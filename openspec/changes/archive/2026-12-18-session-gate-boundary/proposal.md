# Proposal

## Why

The session-gate boundary contradicts itself across three sources. The
query-conventions requirement literally covers every tool that mutates the
host, the code gates only the enumerated mutators, and
`docs/query-conventions.md` names the news read-state markers and the source
extraction as ungated exceptions justified by "changes nothing on the host" —
a claim ADR 0015 contradicts (news marking is a persistent GLEP-42 state
write under a lock) and the extraction spec contradicts (DISTDIR writes
through the Portage fetch). `get_config_update_draft` and `cancel_install`
are ungated and unrecorded: a cancellation leaves no record of the action
itself, and cancelling a pretend run leaves no trace anywhere. Meanwhile six
capability specs restate the gate duty verbatim despite the "not restated per
tool" declaration, and the guided tour's own preamble ("Every host mutation
runs inside a session") already assumes the stricter rule its scenarios 9 and
15 violate. The gate's domain must be defined exactly once, exhaustively —
and the code must match it.

This change introduces spec-level behavior (new gate behavior and a rewritten
convention); `skip_specs` does not apply.

## What Changes

- **BREAKING** Gate and journal the four host writers that run ungated
  today, each following the canonical gate pattern (session check → sync
  guard → work → record):
  - `extract_package_source` and `get_config_update_draft` (scratch
    writers): refuse `no_active_session` when no session is active; record
    success in the session journal — the journal becomes the durable
    cleanup breadcrumb (paths, sizes) for temporary files.
  - `mark_news_read` / `mark_news_unread` (persistent GLEP-42 state writes
    per ADR 0015): gate and journal.
  - `cancel_install`: gate and journal (success vocabulary `cancelled`;
    `no_active_run` records nothing) — the history keeps the fact "the host
    mutation started and was then cancelled", including for pretend runs
    that carry no run record of their own.
- Rewrite the query-conventions session-gate requirement with an exhaustive
  domain (every host writer — persistent, scratch, and run cancellation),
  exhaustive exceptions (reads; pretend starts, which change nothing; the
  session tools themselves, which are never recorded in `tools_called.json`
  — true in code today, made explicit in the spec), and the gate order
  (session gate → sync guard → per-tool gates → slot claim last).
- Replace the six verbatim gate restatements (package-keywords,
  package-masking, package-sets, package-license, package-env,
  config-file-updates) with a reference to the query-conventions convention
  plus the per-tool delta (success vocabulary, order, structural gates),
  following the existing reference precedents (the package-license
  sync-guard reference; package-installation's "like every host mutation").
  The "not restated per tool" declaration survives.
- New session requirements in the news, package-source-extraction,
  config-file-updates (draft), and package-installation (cancel_install)
  specs.
- Rewrite the `docs/query-conventions.md` session-gate section; align the
  guided-tour scenarios 9/15/19 (they become consistent with the tour's own
  preamble); add an ADR recording the boundary decision, refining ADR 0021's
  "Every host mutation runs inside a session" — which becomes literally true
  for every host writer.

## Capabilities

### New Capabilities

None — this change modifies existing capabilities.

### Modified Capabilities

- `query-conventions`: the session-gate requirement is rewritten —
  exhaustive domain, exhaustive exceptions (including the session tools'
  never-recorded duty), and the gate order; the sync-guard requirement is
  untouched.
- `news`: new requirement — `mark_news_read`/`mark_news_unread` refuse
  without an active session and journal successful marks.
- `package-source-extraction`: new requirement — `extract_package_source`
  refuses without an active session and journals successful extractions.
- `config-file-updates`: new requirement — `get_config_update_draft`
  refuses without an active session and journals successful drafts; the
  resolver's verbatim gate restatement becomes a reference plus its
  per-tool delta.
- `package-installation`: a new requirement carries the session gate and
  the journal record for cancellations; the existing `cancel_install`
  requirement is unchanged — the operator-command documentation stays as
  the behavioral layer beside the structural gate.
- `package-keywords`, `package-masking`, `package-sets`, `package-license`,
  `package-env`: the verbatim gate restatement is replaced by a reference
  plus the per-tool delta; no behavior change for these tools.

## Impact

- Code: `src/mcp_gentoo/news.py`, `package_source_extraction.py`,
  `config_updates.py`, `package_install.py` — gate and record following the
  `profiles.py` canonical pattern; the `@guard_during_sync` decorators come
  off the affected handlers (a decorator runs the sync guard before the
  body's session gate, inverting the order convention), with both checks
  moving into the handler bodies in canonical order.
- Tests: integration coverage for the new refusals and journal records
  (real Portage); `tests/prompts/` review — scenarios 9/15/19 change
  behavior, and the group prompt text for news, source extraction,
  config-file-updates, and package installation goes stale (the four tools
  gain a `no_active_session` refusal in their response contract).
- Docs: `docs/query-conventions.md` session-gate section; one new ADR in
  `docs/adr/`.
- No MCP tool is added, renamed, or removed — no README tools-section
  regeneration.
- Conventions touched: the session journal (new recorded callers; the
  audit-gap warning convention applies unchanged), and the sync-guard
  composition (decorator → handler body). The Portage access boundary is
  unchanged — news marking already runs through the `portage_news` adapter.
  Packaging, deployment, and secrets are untouched.
- Verified during exploration (in-repo, not assumed): the scratch root is
  configurable (`[extraction]` root, `config.py`), so "scratch is ephemeral"
  holds only for the default `/tmp/mcp-gentoo` — journaling scratch writes
  does not depend on that premise. The session tools perform no
  self-recording today (zero `record_*` calls in `session_history.py`).