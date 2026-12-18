# Design

## Context

See proposal.md — Why. The state that shapes the approach:

- The gate duty is inlined per handler, canonically in
  `profiles.py:1149-1162`: `current_session()` → `refusal()` → work →
  `record_mutation(..., success_status=...)`. ADR 0021 rejected a
  registration-time wrapper: unit suites call handlers directly, and the
  success vocabulary is handler knowledge.
- `guard_during_sync` (sync_guard.py:33) is a decorator running a global
  `sync_state.guard_response()` check before the handler body. The four
  newly gated tools use it (extract, both news marks) or lack any sync
  check (draft, cancel). A decorator can never run after the body's
  session gate, so the order convention (session → sync) forces the sync
  check into the handler bodies.
- `record_mutation` records only when the payload's status equals the
  handler-named success status; journal-write failure adds
  `audit_recorded: false` to the payload and logs a warning
  (session_journal.py:545-574). The convention applies unchanged to the
  new callers.
- The draft handler's docstring — the client-facing MCP description —
  states "no session is required" (config_updates.py:925-926), and the
  config-file-updates spec said the same; both change here.
- The session tools perform no self-recording (zero `record_*` calls in
  session_history.py) — the new spec requirement makes the existing
  behavior explicit.
- Real run starts are session-gated (package_install.py:166), so at
  cancellation time the starting session is normally still active.

## Goals / Non-Goals

**Goals:**

- Code matches the rewritten domain: news marks, extraction, drafts, and
  cancellation gate and journal, in the canonical order.
- The convention is stated once (query-conventions); per-tool specs carry
  a reference plus their delta.
- Docs, guided tour, group prompts, and one new ADR match the boundary.

**Non-Goals:**

- No centralizing the gate into a wrapper or decorator — ADR 0021's
  rejection stands; the "single shared path" means the shared
  `session_journal` API and the single convention text, not one call site.
- No test-helper deduplication (finding T4-9) — a follow-up change; its
  root cause (the distributed duty) is now spec-documented.
- No changes to pretend-run semantics, session-tool lifecycle, or the
  journal format.
- News sync-guard behavior (globally refused mid-sync via the decorator,
  currently unspecced) is preserved exactly — the decorator-to-body move
  keeps the same `guard_response()` call.
- No README tools-section regeneration: no tool is added, renamed, or
  removed.

## Decisions

1. **Inline canonical gate + recording for the four writers** — each
   handler gains `current_session()` → `refusal()` at the top and
   `record_mutation(...)` at the success exit, following profiles.py.
   *Alternatives:* a gate decorator (rejected — recording needs handler
   knowledge, so the duty would split across two mechanisms); conditional
   recording without the gate (explored and rejected by the owner: the
   journal must always show scratch writes, so the session must always
   exist); tool-side auto-start of a session (rejected — deviates from
   ADR 0021's deliberate-start model, accumulates orphan sessions, and
   changes the response contract to carry an id the caller never asked
   for).
2. **Sync checks move into the handler bodies** for extract and the news
   marks, placed after the session check — the decorator inverts the order
   convention. Semantics are preserved by calling the same
   `sync_state.guard_response()`.
3. **Success vocabulary per tool:** news marks and drafts record on `ok`
   (a news batch with rejected items still reports `ok`); extraction
   records on `ok` and `partial` — a partial extraction wrote files that
   still need cleaning, and the cleanup breadcrumb is the point;
   cancellation records on `cancelled`. `no_active_run`, failures, and
   refusals record nothing (success-only, ADR 0021).
4. **Cancellation records in the caller's active session**, not the run's
   session. Normal case: the run's session is still active, so start,
   cancellation, and the run-record finalization (install_runner.py:873-874,
   unchanged) land in one journal. Lapsed case: the operator starts a
   session, the cancellation records there, and the run record is still
   finalized in the old one — "started in S, cancelled from T" is honest
   history. *Alternative* (write into the run's session) rejected: the
   journal is written into the live session, and the cancellation belongs
   to the current request.
5. **Per-tool spec cleanup is reference + delta**, keeping each
   requirement's scenarios: the description points at the query-conventions
   convention and keeps the tool-specific facts (journal entry contents,
   named artifacts). Precedents: the package-license sync-guard reference
   and package-installation's "like every host mutation". *Alternative*
   (REMOVED outright) rejected: it would drop the named-artifact
   specificity and the per-tool scenario-to-test mapping.
6. **The cancellation spec is an ADDED sibling requirement**, not a
   modification of the long `cancel_install` requirement: one behavior per
   requirement, and the existing text stays untouched (the modified
   version breached the 500-character description guidance).
7. **ADR 0032, "The session-gate boundary: every host writer is gated and
   journaled"** — records the domain by principle (every host writer:
   persistent mutators, scratch writers, news marks, run cancellation), the
   exhaustive exception classes (tools that write nothing — reads and
   pretend starts; the session tools, which are the journal's own interface
   and can never record themselves), the gate order, the distributed
   inline enforcement extending ADR 0021, and the superseded claims: the
   docs' "changes nothing on the host" rationale for news and extraction
   (contradicted by ADR 0015's locked GLEP-42 state writes), and the
   config-file-updates "require no session" sentence. After this change
   ADR 0021's "Every host mutation runs inside a session" is literally
   true for every host writer.
8. **Client-facing docstrings change with the behavior** — the draft
   handler's "no session is required", and the news/extract/cancel
   docstrings' status lists gain `no_active_session`; the docstring is the
   MCP description by construction.

## Risks / Trade-offs

- **BREAKING for clients**: the four tools now refuse without a session →
  the refusal reason directs the caller to `start_session`; tour scenarios
  9/15/19 and the group prompts teach the flow; the ADR records the
  boundary shift.
- **Exploratory friction**: extraction without a session now refuses, so
  read-heavy investigation pays a start/close pair → accepted by the
  owner: journal visibility of scratch writes wins; `start_session` is
  cheap and the refusal is self-teaching.
- **Journal size**: extraction records carry the full per-distfile
  accounting, never capped → bounded by the configured extraction limits;
  `get_session_record` paginates the call list.
- **Decorator-to-body move drifts behavior** → same `guard_response()`
  call, same statuses; integration tests cover the sync refusal for
  extract and the news marks.
- **Scratch root configured off /tmp** (persistent storage) → the
  justification for gating never leaned on ephemerality; the journal
  record is configuration-independent.

## Migration Plan

No data migration — the journal format is unchanged and no state moves.
Ship as one release; rollback is a revert (clients simply regain
session-less calls to the four tools). The project does not deploy; the
admin applies the new package per the usual Gentoo flow.