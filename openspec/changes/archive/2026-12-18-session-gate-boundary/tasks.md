# Tasks

## 1. News marks: gate + journal

- [x] 1.1 In `src/mcp_gentoo/news.py`, gate `handle_mark_news_read` and `handle_mark_news_unread`: remove the `@guard_during_sync` decorators, put the session check (`current_session()` → `refusal()`) and the sync check (`sync_state.guard_response()`) into the handler bodies in canonical order (session first, then sync — the profiles.py:1149-1162 pattern), and record success with `record_mutation(..., success_status="ok")`; add `no_active_session` to both docstrings' status lists (the docstring is the client-facing description). Verification: `uv run pytest tests/unit/test_news.py tests/unit/test_sync_guard.py` passes; `uv run ruff check src/mcp_gentoo/news.py` and `uv run mypy src/mcp_gentoo/news.py` clean; the docstrings no longer omit the refusal.
- [x] 1.2 Integration tests in `tests/integration/test_news.py`: a mark with no active session reports `no_active_session` and leaves both state lists unchanged; a mark inside a session succeeds and `tools_called.json` carries the call record with the applied and rejected items; with no session and a sync running, the mark reports `no_active_session` (session gate first). Verification: the new tests pass in the QEMU suite (`make qemu_test`), each asserting its expected status and journal content.

## 2. Extraction: gate + journal

- [x] 2.1 In `src/mcp_gentoo/package_source_extraction.py`, gate `handle_extract_package_source`: remove `@guard_during_sync`, add the session check and the sync check to the handler body in canonical order, and record on `ok` and on `partial` (a partial extraction wrote files that still need cleaning — two `record_mutation` calls, the second a no-op on a non-matching status); add `no_active_session` to the docstring's status list. Verification: `uv run pytest tests/unit/test_source_extraction.py` passes; ruff and mypy clean on the module.
- [x] 2.2 Integration tests in `tests/integration/test_source_extraction.py`: extraction with no active session reports `no_active_session` and downloads and extracts nothing; an extraction inside a session records a journal entry carrying the per-distfile accounting the response returned; a partial extraction is recorded; the sync refusal (`sync_in_progress`) still fires inside a session. Verification: the new tests pass in the QEMU suite (`make qemu_test`).

## 3. Config-update drafts: gate + journal

- [x] 3.1 In `src/mcp_gentoo/config_updates.py`, gate `handle_get_config_update_draft`: add the session check at the top of the handler body (no sync guard — the tool reads configuration, not the tree), record success with `record_mutation(..., success_status="ok")`, and rework the docstring: replace "Nothing on the host changes: no session is required" with the session requirement and add `no_active_session` to the status list. Verification: `uv run pytest tests/unit/test_config_updates.py` passes; `uv run grep -n "no session is required" src/mcp_gentoo/config_updates.py` returns nothing; ruff and mypy clean.
- [x] 3.2 Tests for the draft gate (unit with an isolated journal root where the fixture allows, otherwise integration): a draft call with no active session reports `no_active_session` and writes no draft file; a draft inside a session records a journal entry naming the draft path. Verification: the new tests pass via `make test-unit` (or `make qemu_test` if placed in integration), asserting the refusal status, the absence of the draft file, and the journal record.

## 4. Cancellation: gate + journal

- [x] 4.1 In `src/mcp_gentoo/package_install.py`, gate `handle_cancel_install`: add the session check at the top of the body, record success with `record_mutation(..., success_status="cancelled")` (a `no_active_run` response records nothing), and add `no_active_session` to the docstring's status list; the run-record finalization in the runner stays untouched. Verification: `uv run pytest tests/unit/test_package_install.py` passes; ruff and mypy clean.
- [x] 4.2 Integration tests in `tests/integration/test_package_install.py`: cancellation with no active session reports `no_active_session` and the run is untouched; a cancellation inside a session records a journal entry with the `cancelled` status and the terminated pid while the run's own record is still finalized with the cancelled outcome; cancelling a pretend run inside a session leaves the cancellation record even though the pretend run carries no run record; a `no_active_run` response leaves the journal without a cancellation entry. Verification: the new tests pass in the QEMU suite (`make qemu_test`).

## 5. ADR and docs

- [x] 5.1 Write `docs/adr/0032-*.md`, "The session-gate boundary: every host writer is gated and journaled", per design decision 7: the domain by principle (persistent mutators, scratch writers, news marks, run cancellation), the exhaustive exception classes (tools that write nothing — reads and pretend starts; the session tools, the journal's own interface, never recorded in `tools_called.json`), the gate order, the distributed inline enforcement extending ADR 0021, and the superseded claims (the docs' "changes nothing on the host" rationale, contradicted by ADR 0015; the config-file-updates "require no session" sentence). Short, numbered, English, in `docs/adr/` per the docs convention. Verification: the file exists and references ADR 0015 and 0021; `make doc` builds without errors.
- [x] 5.2 Rewrite the session-gate section of `docs/query-conventions.md`: the domain is every host writer; the exceptions are exhaustive (reads, pretend starts, session tools — never recorded); state the gate order; delete the "the news read-state markers, the source extraction — stays ungated" sentence and its "changes nothing on the host" rationale; link the new ADR. Verification: the section matches the rewritten query-conventions spec; `uv run grep -n "stays ungated" docs/query-conventions.md` returns nothing; `make doc` builds.

## 6. Prompts and tour (response-contract review)

- [x] 6.1 Review and update `tests/prompts/` for the four tools' changed response contract: `global.md` scenarios 9 (news round-trip) and 15 (source extraction) now run inside a session or observe the refusal→`start_session` lesson; scenario 19's observations gain the structural gate and the cancellation journal entry ("the operator gate is behavioral" is no longer the whole story); the group files `news.md`, `package-source-extraction.md`, `config-file-updates.md`, and `package-installation.md` lose any claim that these tools work without a session and gain the refusal-lesson text the other groups carry. Verification: `uv run pytest tests/unit/test_prompt_coverage.py` passes; a manual re-read of the touched files finds no stale ungated claims.

## 7. Final checks

- [x] 7.1 Full verification: `make check` (install, lint, typecheck, unit tests, doctor) exits 0; `make doc` builds; `openspec validate session-gate-boundary --strict` passes. Verification: all three commands exit 0.

## Workflow follow-up

- Archive the change after review; the `change.archive.completed` lifecycle action (commit-and-push) runs automatically per `openspec/config.yaml`.
- File the T4-9 follow-up (test-helper deduplication for the distributed gate duty) as its own change — explicitly out of scope here.