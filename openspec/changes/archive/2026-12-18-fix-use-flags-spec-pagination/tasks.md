# Tasks

Design note: this change is spec-text only — no code, no new dependencies, no
migration — and the implementation and docs already conform to the requirement
being added, so none of the design artifact's creation conditions (cross-cutting
change, new dependency or data-model change, security/performance/migration
complexity, ambiguity needing technical decisions) apply; design.md is
deliberately skipped. The one wording decision — delegate the default limit,
the `invalid_page` domain, and the per-page semantics to query-conventions
instead of restating them — is carried by the delta and the proposal.

## 1. Conformance verification (no edits expected)

- [x] 1.1 Confirm the implementation already matches the delta: both scanning
  handlers in `src/mcp_gentoo/use_flags.py` accept `offset`/`limit` (default
  `DEFAULT_LIMIT` from `query_args`), refuse outside the domain via
  `require_page`, return `total`, and order deterministically — flag names
  alphabetical; package entries by sorted CP (`sorted(by_cp)` in
  `portage_read.py`, one entry per package). Verification: reading both
  handlers and the package assembly confirms every clause of the delta
  requirement; no source edits result.
- [x] 1.2 Confirm the docs already pin the behavior:
  `docs/use-flags.md` "Pagination, performance, and long calls" documents
  `offset`/`limit` (default limit 64, no hard maximum), the `total` count,
  deterministic order, and `invalid_page` refusal. Verification: the section
  matches the delta's requirement; no docs edits result.

## 2. Final gate

- [x] 2.1 `openspec validate fix-use-flags-spec-pagination --strict` passes.
  Verification: the command exits 0.
- [x] 2.2 `make check` passes — unchanged code stays green; no tool, argument,
  or response-contract change, so the `tests/prompts/` review and the README
  tools-section rules do not trigger. Verification: the command exits 0.

## Workflow follow-up

- Archive the change (`openspec-archive-change`): the delta syncs into
  `openspec/specs/use-flags/spec.md`, then the lifecycle's commit-and-push
  action commits the archived change and the synced spec.