# Tasks

## 1. Sync convergence — code, tests, prompts, docs

- [x] 1.1 Capture the synchronization output tail and carry it in the sync state:
      add a bounded failure-tail field to `sync_state.SyncStatus` set by
      `record_finish`; in `repo_sync._run_sync`, keep the subprocess stderr tail
      from `communicate()` (today drained and discarded) instead of throwing it
      away, and use the spawn-failure `OSError` text as the reason on the
      returncode-127 path. Verify: `tests/unit/test_repo_sync.py` gains cases —
      a fake process exiting non-zero with stderr bytes yields a status carrying
      the capped tail, and the spawn-failure path yields the exception text;
      `make check` passes.
- [x] 1.2 Converge `handle_sync_status` (`repositories.py`) onto the contract:
      map `SyncPhase.COMPLETED` to status `completed` (not `success`); **remove
      the now-redundant `phase` field** (D6 — the `phase` fields of
      `install_status` and `search_status` are different and stay); change the
      news-block gate from `payload["status"] == "success"` to `== "completed"`
      so the news block does not silently disappear on success; add
      `started_at`/`finished_at` (host-local ISO-8601, `finished_at` null while
      running) to every result; add a `reason` carrying the capped tail to the
      `failed` payload; update the client-facing docstring's Returns section.
      Verify: `tests/unit/test_repositories.py` — update the `success`
      assertions to `completed` (lines 690, 712, 880, 951, 971) and the
      finalized-journal-record shape (883-887), assert `phase` is gone from the
      response, the news block is present on `completed`, and a `reason` is
      present on `failed`; `make check` passes.
- [x] 1.3 Carry the failure `reason` into the journal record (D7): make
      `_finalize_journal` store `reason` alongside `{status, repositories,
      results}` when the synchronization failed. Verify: a unit test asserts the
      finalized journal record of a failed sync carries the reason; `make check`
      passes.
- [x] 1.4 Update the integration assertion the rename breaks:
      `tests/integration/test_session_history.py:185` (`success` → `completed`).
      Verify: the line is edited; the integration suite run against the QEMU
      harness is covered by task 2.1.
- [x] 1.5 Review and update `tests/prompts/` for the changed `sync_status`
      response contract — `success` → `completed`
      (`tests/prompts/global.md:188,192`), the removed sync `phase` field
      (`tests/prompts/read-only.md:99` references it), and the new time fields
      and failed `reason`. Verify: `tests/unit/test_prompt_coverage.py` passes.
- [x] 1.6 Update `docs/repositories.md`'s `sync_status` example — status
      `completed`, replace the `phase` references (lines 185, 193-194) with
      `status`, add `started_at`/`finished_at`, the failed `reason`, and the
      `observed_at` that review finding D3-4 flags as missing. Verify: the
      documented fields match `handle_sync_status`'s payload and `make doc`
      builds.

## 2. Integration verification on real emerge

- [x] 2.1 Add an integration test that a failing `emerge --sync` yields a
      `sync_status` `failed` whose `reason` carries emerge's diagnostic text, and
      confirm on the QEMU harness which stream `emerge --sync` writes its
      diagnostics to — the capture in 1.1 targets stderr; adjust it to the other
      stream if the harness shows it is not stderr. Verify: the test in
      `tests/integration/test_repositories.py` passes against the QEMU harness.

## 3. Conformance and final check

- [x] 3.1 Confirm `install_status`, `uninstall_status`, `depclean_status`, and
      `search_status` conform to the new contract with no code change, per the
      design's conformance table. Verify: manual review against the table finds
      no gap; any gap found is recorded as a follow-up rather than fixed in this
      change.
- [x] 3.2 Full check after all groups. Verify: `make check` exits 0.