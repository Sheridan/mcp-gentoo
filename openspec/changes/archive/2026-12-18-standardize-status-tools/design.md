# Design

## Context

See `proposal.md` — Why. The five status tools (`install_status`,
`uninstall_status`, `depclean_status`, `sync_status`, `search_status`) have
never shared a written contract; only `observed_at` reached `query-conventions`
(the «Status tools carry the server's observation time» requirement), and each
capability spec restates its own state vocabulary inline.

Two structural facts shape the approach:

- The run family (`install`/`uninstall`/`depclean`) already shares one state
  machine — `RunOutcome` in `install_state.py` — and already carries the full
  failure shape (`problem_class`, `reason`, `next_step`) and the time fields
  (`started_at`/`finished_at`/`elapsed`). They conform to the contract this
  change writes; they need no behavior change.
- `sync_status` is the outlier. Its subprocess output is captured but
  **discarded** at `repo_sync.py:134` (`process.communicate()` drains the
  streams and throws the bytes away), so no tail exists anywhere in
  `SyncStatus` to surface. Its failed result is `{repository, returncode, ok}`
  with no `reason`; it lacks `started_at`/`finished_at`; and it names its
  success state `success` where the family says `completed`. It also carries a
  `phase` field that the rename would turn into a byte-for-byte duplicate of
  `status` (D6).

The status handlers are not gated by the synchronization guard (the guard sits
on the start tools), which the contract's pull-style clause makes explicit.

## Goals / Non-Goals

**Goals:**

- One written status-tools contract in `query-conventions` — the single source
  for the state vocabulary, the failure/reason shape, the output-tail policy,
  and the time fields.
- Converge `sync_status` onto the contract, including the **BREAKING**
  `success` → `completed` rename and a failed-result `reason` shaped from a
  capped subprocess-output tail.
- Record that the other four tools were checked against the contract and
  conform, so «all five» is answered with evidence rather than assumption.

**Non-Goals:**

- No code de-duplication of the run-status mechanics (`_busy_payload`,
  `_compute_leftovers`, the parallel status handlers). That is review candidate
  CH-6 (`extract-shared-run-status`), a separate P1 refactor; mixing it here
  would blend a behavior change with a refactor.
- No centralization of the run-family specs' inline vocabulary restatements.
  They are consistent with the contract today; trimming them is a behavior-
  preserving docs pass that can follow independently.
- No behavior change to `search_status` — it is freed from the run machine, not
  reshaped.
- No ADR: the decisions below are contract-level conventions recorded in
  `query-conventions`, not load-bearing environment or architecture choices
  (contrast `docs/adr/0001`–`0005`).

## Decisions

**D1 — `success` → `completed` (BREAKING).** The run family already reports
`completed`; `success` is the same meaning under a different word. Unifying to
one vocabulary is the point of the change. *Alternative considered:* keep
`success` and document it as a deliberate exception in `query-conventions` —
rejected, because it preserves the exact two-vocabulary drift this change
exists to remove and forces a client to learn both.

**D2 — output tail rides in `reason` only when the domain has no other
diagnostic source.** This is the rule that reconciles the two existing failure
styles under one principle:

| Tool | Recoverable diagnostic source? | Failed `reason` |
|---|---|---|
| `install_status` | build log on disk + `package_install_work_files` | classifies (`problem_class`), no raw tail |
| `uninstall`/`depclean` | none dedicated; emerge lines are the record | carries emerge's lines |
| `sync_status` | none — the pipe is the only record | carries a capped tail |

`install_status`'s «no output tails» rule is justified by a dedicated
diagnostics capability; `sync_status` has no such capability and no log file, so
its capped tail *is* the reason rather than a violation of the no-tails rule.
*Alternatives considered:* a uniform ban (sync would lose its only diagnostic —
worse than the status quo) and a uniform permit (install would dump build logs,
contradicting its own spec). Both rejected.

**D3 — `search_status` is freed as a job variant.** It tracks an in-memory job
with a call status (`ok`/`not_found`) and a job phase (`running`/`completed`/
`failed`), not a `RunOutcome` run. The contract's skeleton (pull-style,
`observed_at`, reason-on-problem) applies; the run state vocabulary and run
time bounds do not. *Alternative considered:* folding search into the run
machine — rejected, it would misrepresent a job's lifecycle as a run's.

**D4 — a tool declares the subset of states that apply to its run.** Sync is
not cancellable and reports no orphaned state; requiring all six would force it
to invent states it cannot reach. The vocabulary requirement therefore says a
tool reports only the states that apply. *Alternative considered:* mandate all
six — rejected for the same reason.

**D5 — scope is contract + all five.** Chosen by the owner over the minimal
«contract + sync only». The conformance check below shows the convergence work
concentrates on sync; the other four are verified, which is the evidence D5
asks for.

**Where the contract lives — extend `query-conventions`, not a new
capability.** `query-conventions` already owns the cross-cutting status
convention (`observed_at`) and the «defined once here, not restated per tool»
principle. A new capability would fragment the status rules across two specs.

**How sync's tail reaches the response.** `repo_sync._run_sync` captures the
tail from `communicate()`'s return (today discarded), threads it through
`sync_state.record_finish` into `SyncStatus`, and `handle_sync_status` places
it in the failed payload. The spawn-failure path (emerge missing, returncode
127) already has the `OSError` text at hand and uses it as the reason. The
retained tail is a bounded slice (last N bytes); `communicate()` already buffers
the full output, so capping what is *kept* does not change peak memory.

**D6 — remove the redundant `phase` field from `sync_status`.** After D1's
rename, `status` becomes `str(phase)`, so the `phase` field (`idle`/`running`/
`completed`/`failed`) turns into a byte-for-byte duplicate of `status`. `phase`
was never in the `repositories` spec — an undocumented response field — so
removing it changes no spec requirement; it aligns the response with the
contract, where `status` is the canonical state field. *Alternatives considered:*
keep `phase`, or keep it and document it as identical to `status` — both
rejected: a field that can only ever duplicate another is noise a client learns
twice. *Scope note:* this is specific to `sync_status`. The `phase` fields of
`install_status` (the build phase — unpack/compile/…) and `search_status` (the
job phase) are different, meaningful fields and are **not** removed; only
sync's lifecycle `phase`, which the rename makes redundant, goes.

**D7 — the journal record carries the failure `reason`.** The session journal
is the audit trail, and «tool output hides nothing» extends to it: when a
failed sync is finalized, `_finalize_journal` stores the failure `reason`
alongside `{status, repositories, results}`, so the reason survives beyond the
ephemeral `sync_status` response. This widens the journal record's payload on a
failed sync only. *Alternative considered:* leave the journal as-is (reason only
in the response) — rejected: the journal is the persistent record, and dropping
the reason there loses the failure's only diagnostic (sync has no log file, per
D2).

## Conformance check (the evidence for D5)

| Contract clause | sync | install | uninstall | depclean | search |
|---|---|---|---|---|---|
| state vocabulary | ✗ `success` | ✓ | ✓ | ✓ | n/a (job) |
| failed `reason` | ✗ | ✓ | ✓ | ✓ | ✓ |
| tail policy | n/a → adds tail | ✓ (bans) | ✓ (lines) | ✓ (lines) | n/a |
| `started_at`/`finished_at` | ✗ | ✓ | ✓ | ✓ | ✓ |
| `elapsed` | ✓ | ✓ | ✓ | ✓ | ✗ (job) |
| `observed_at` | ✓ | ✓ | ✓ | ✓ | ✓ |
| pull-style / ungated | ✓ | ✓ | ✓ | ✓ | ✓ |

Only `sync_status` carries a ✗ that this change closes. The run family conforms
without change; search conforms to the skeleton and is exempt from the run
clauses by D3.

## Risks / Trade-offs

- **BREAKING rename** — a client keying on sync's `success` breaks. → It is
  pre-1.0; called out in the proposal and changelog. The rename is **not** a
  single point: it touches the `handle_sync_status` status mapping, the
  news-block gate (`payload["status"] == "success"` must become `== "completed"`
  or the news block silently disappears on success), the journal record's
  `status` (stored via `_finalize_journal`), the removal of the now-redundant
  `phase` (D6), and roughly seven test assertions across
  `tests/unit/test_repositories.py` and `tests/integration/test_session_history.py`.
  Rollback is reverting the mapping.
- **Tail capture assumes the diagnostic stream** — if `emerge --sync` writes its
  errors to stdout rather than stderr, a stderr-only tail misses them. → Verify
  on the target host / QEMU harness before implementation (the proposal's
  environment constraint); the spec says «output tail», stream-agnostic, so the
  finding changes only the capture, not the contract.
- **Orphaned sync after a daemon restart** — a restarted daemon detects the
  orphan's pid but cannot know its output. → The reason field is
  `str | None` and tolerates absence; a post-restart status reports `idle`
  regardless, so no failed-without-reason state is reachable.
- **Scope creep** — the full contract invites refactoring the run family. →
  Non-Goals exclude CH-6 de-duplication and spec centralization.

## Migration Plan

The migration is the BREAKING rename (`success` → `completed`) plus the removal
of the now-redundant `phase` field (D6) — a client reading `sync_status.phase`
must switch to `status`. No persisted state changes (sync status is in-memory
plus a pid file). The journal record gains a `reason` on failure (D7), additive
to the record shape. The tail capture and time fields are additive. Rollback:
revert the `SyncPhase` → status mapping, the `phase` removal, and the payload
fields.

## Open Questions

- **Which stream carries `emerge --sync` diagnostics** (stderr vs stdout)?
  Deferred to verification on the target host before implementation; it changes
  the capture line, not the specs or the task breakdown.
- **Centralize the run-family specs' inline vocabulary** into a reference to the
  contract? Deferred — behavior-preserving, independent of this change.