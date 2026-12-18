# Proposal

## Why

The five `*_status` tools have never had a written shared contract — only
`observed_at` reached `query-conventions`. Without a standard, `sync_status`
drifted: on failure it returns `{repository, returncode, ok}` with no `reason`,
violating both «Tool output hides nothing» and «Failure statuses SHALL carry a
human- and LLM-readable reason» (`query-conventions:124-129`). This is audit
finding S1-3, first recorded 2026-12-11 and still unfixed. It also lacks the
run family's `started_at`/`finished_at` and names its success state `success`
where every other run tool says `completed`. Standardizing the class now closes
S1-3 at its root instead of patching the symptom, and gives an LLM client one
status vocabulary to learn across all five tools.

## What Changes

- **`query-conventions` — a status-tools contract.** One shared requirement
  every status tool meets: the read-only pull-style skeleton; the run state
  vocabulary `idle` / `running` / `completed` / `failed` / `cancelled` /
  `orphaned`, with a tool declaring the subset that applies to its run; the
  failure shape (a `reason` is mandatory; `problem_class`, `failed_package`,
  and `next_step` are optional); an output-tail policy — a capped tail rides in
  the `reason` only when the domain has no other diagnostic source; the time
  fields `started_at` / `finished_at` / `elapsed`; and a job-variant clause
  that frees `search_status` from the run machine.
- **BREAKING — `repositories`: `sync_status` converges on the contract.** It
  reports `completed` instead of `success` and drops the `phase` field that the
  rename would turn into a duplicate of `status`; it carries `started_at` and
  `finished_at`; and a `failed` result carries a `reason` shaped from a capped
  tail of the `emerge --sync` subprocess output — the pipe is the sync's only
  diagnostic record, so the tail *is* the reason rather than a violation of the
  no-tails rule that governs `install_status`. The session-journal record of a
  failed sync carries that `reason` too, so the audit trail keeps the failure's
  only diagnostic.
- **Verified, not changed.** `install_status`, `uninstall_status`, and
  `depclean_status` are checked against the contract and already conform (full
  run machine, failure classification plus reason, time fields); `search_status`
  conforms to the skeleton and is freed from the run machine as a job variant.
  None of the four takes a behavior or spec change; the conformance analysis is
  recorded in `design.md`.

## Capabilities

### New Capabilities

None — the contract extends the existing `query-conventions` capability, which
already owns the cross-cutting status convention (`observed_at`).

### Modified Capabilities

- `query-conventions`: gains the status-tools contract — state vocabulary,
  failure/reason shape, output-tail policy, time fields, read-only pull-style
  skeleton, and the job-variant exemption for `search_status`.
- `repositories`: the synchronization-status requirement changes — `sync_status`
  reports `completed` instead of `success` (**BREAKING**) and drops its redundant
  `phase` field, carries `started_at`/`finished_at`, and a `failed` result
  carries a `reason` shaped from a capped subprocess-output tail; the
  session-record-finalization requirement changes so a failed sync's journal
  record carries that `reason`.

## Impact

- **Code:** `sync_state.py` (carry the subprocess tail; `COMPLETED` maps to
  `completed`, not `success`), `repo_sync.py` (capture the tail from
  `communicate()`, which currently drains and discards it), `repositories.py`
  (`handle_sync_status` payload, its news-block gate, the dropped `phase` field,
  and `_finalize_journal` carrying the failed `reason`, plus the client-facing
  docstring). The run family and search take no code change.
- **Tests:** `sync_status` unit tests (state rename, dropped `phase`, news gate,
  new fields, failed reason, journal record) and the integration assertion in
  `test_session_history.py`; the rest are unaffected. Prompt-coverage review per
  `openspec/config.yaml` because the response contract changes.
- **Docs:** `docs/repositories.md`'s `sync_status` example (review D3-4 already
  flags a missing `observed_at` there).
- **Breaking:** a client keying on sync's `success` state must switch to
  `completed`, and a client reading `sync_status.phase` must switch to `status`.
- **Conventions:** this change lives entirely in the `query-conventions` status
  contract; it does not touch logging, Portage access, packaging, deployment,
  or secrets.
- **Environment constraint to verify on the target host before implementation:**
  which stream `emerge --sync` writes its diagnostics to — the tail capture
  assumes stderr and must be confirmed against a real failing sync rather than
  assumed.