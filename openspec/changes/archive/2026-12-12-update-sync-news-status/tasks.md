# Tasks

## 1. Sync state: the news snapshot

- [x] 1.1 Add the `NewsSnapshot` value (status `unread_news` /
  `no_unread_news` / `unavailable`, `unread_total`, per-repository rows,
  reason), the optional `news` field on `SyncStatus` (default `None`,
  appended last so existing constructions are untouched), and the
  `record_news` step that attaches a snapshot only when the tracked sync
  succeeded — in `src/mcp_gentoo/sync_state.py`; unit coverage in
  `tests/unit/test_sync_state.py`: snapshot attaches after a completed
  sync, `record_news` is a no-op on a failed or running status, and a fresh
  status reports `news=None`. Verify: `pytest tests/unit/test_sync_state.py`
  passes.
- [x] 1.2 Keep `sync_state` Portage-free: the snapshot is plain data built
  by the caller. Verify: `tests/unit/test_portage_boundary.py` passes
  unchanged (no new sanctioned importer).

## 2. Runner: the post-success count

- [x] 2.1 Add the injectable `_count_news` seam in `src/mcp_gentoo/repo_sync.py`
  — a module-level indirection defaulting to a thin wrapper over
  `portage_news.count_news(None)` that maps the facade result: ok with
  `total_unread > 0` → `unread_news` (rows only for repositories with
  unread items), ok with zero → `no_unread_news`, a non-ok facade status or
  any exception → `unavailable` with the reason (exception logged to stderr,
  never raised); reword the module docstring so "imports no Portage" stays
  true of the sync itself and names the facade as the only post-success
  crossing. Verify: `pytest tests/unit/test_repo_sync.py` passes with the
  seam replaced (no emerge, no Portage, no network).
- [x] 2.2 Wire the count into `_run_sync`: after `record_finish`, when every
  result is ok, build the snapshot through `_count_news` and hand it to
  `sync_state.record_news`; a failed sync counts nothing. Unit coverage:
  success records an `unread_news` snapshot, zero-unread success records
  `no_unread_news`, failure records no snapshot, a raising counter records
  `unavailable`. Verify: `pytest tests/unit/test_repo_sync.py` passes and
  `pytest tests/unit/test_portage_boundary.py` still passes.

## 3. Tool response: status and news block

- [x] 3.1 Extend `handle_sync_status` in `src/mcp_gentoo/repositories.py`:
  the `status` key mapped from the phase (`idle` / `running` / `success` /
  `failed`, `phase` unchanged), and the `news` block on `success` only —
  `unread_news` with `unread_total`, `by_repository`, and an
  attention-phrased `reason` naming the news tools; `no_unread_news` with
  `unread_total: 0` and an empty breakdown; `unavailable` with a reason for
  both a failed count and a missing snapshot (the finish→snapshot gap); no
  `news` key otherwise. Update the handler docstring — it is the
  client-facing description. Unit coverage in
  `tests/unit/test_repositories.py`: the four status mappings, the three
  news shapes, the gap fallback, and absence on running/failed/idle.
  Verify: `pytest tests/unit/test_repositories.py` passes.
- [x] 3.2 Confirm the six news tools and their guards are untouched:
  `pytest tests/unit/test_news.py tests/unit/test_portage_news.py
  tests/unit/test_sync_guard.py` passes unchanged.

## 4. Prompts

- [x] 4.1 Review and update `tests/prompts/` for the changed `sync_status`
  response contract — the sync-flow sections of `groups/repositories.md`,
  the sync scenario in `global.md`, and any Covers block exercising
  `sync_status`: the prompts must exercise the `status` key and the post-sync
  `news` block (including the unread-news attention path) where the scenario
  reaches a finished sync. Verify:
  `pytest tests/unit/test_prompt_coverage.py` passes.

## 5. Final verification

- [x] 5.1 Run the full gate: `make check` passes (ruff lint and format, mypy
  strict, the whole unit suite) with every test above green.
- [x] 5.2 Validate the change's artifacts: `openspec validate
  update-sync-news-status --strict` passes.

## Workflow follow-up

- Real-Portage confirmation (optional, needs the QEMU harness): run a sync
  in `tests/qemu/` and observe the `news` block in `sync_status` after a
  successful sync — real coverage belongs in `tests/integration` per the
  design rule, not in the unit suite.
- Archive the change after review; the archive lifecycle commits and pushes
  the archived change and its synced specs.