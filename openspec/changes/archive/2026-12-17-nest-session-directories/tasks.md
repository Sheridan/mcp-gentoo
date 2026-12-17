# Tasks

## 1. Grammar and session naming

- [x] 1.1 Extend `_SESSION_NAME_RE` to `\d{4}\.\d{2}\.\d{2}/\d{2}\.\d{2}\.\d{2}\.\d{3}` and make `_session_name` return the two-component relative path; update the grammar unit tests so `2026.12.15/09.14.23.456` matches and `a/b`, `a/b/c`, `/abs`, `../evil`, `..`-forms, and trailing junk are rejected — verification: `uv run pytest tests/unit/test_session_journal.py` passes with the updated grammar cases.
- [x] 1.2 Update the module docstring and `_SESSION_NAME_RE`/`SessionNotFound` docs so the single-resolution-point rule names the slash id — verification: `uv run pytest tests/unit/test_session_journal.py` passes and the docstrings describe the nested layout.

## 2. Storage layout

- [x] 2.1 Rework `_session_dirs` into a two-level walk (date directories → grammar-matching session leaves, sorted by the `(date, time)` tuple, ids as relative paths); update the ordering tests to cover multiple days and same-day sessions — verification: `uv run pytest tests/unit/test_session_journal.py` passes with multi-day ordering cases.
- [x] 2.2 Make `start_session` create the date directory on demand (`mkdir(parents=True)` at `DATA_DIR_MODE` under the journal lock) and keep the taken-name bump loop working on the nested path, including a bump that crosses midnight — verification: unit tests show a session started on a fresh date creates both directories and two starts within one millisecond get distinct nested directories.
- [x] 2.3 Keep `_require_session_dir` as the single id-to-path resolution point (grammar check before the filesystem) with the slash id — verification: the traversal test (`test_session_id_grammar_rejects_traversal`, extended with slash forms) passes.

## 3. Active session and index readers

- [x] 3.1 Rework `current_session` to walk the date directories backwards, taking the first that holds a grammar-matching session leaf, then the newest leaf inside it for the liveness check — verification: the liveness tests (fresh, lapsed, restart-adoption, late-comment) pass, plus a new case where the newest date directory is empty and an older day holds the most recent session.
- [x] 3.2 Switch `SessionMeta`, `_read_meta`, `session_infos`, and `iter_session_ids` to relative-path ids, comparing the active session by relative path — verification: `uv run pytest tests/unit/test_session_journal.py tests/unit/test_session_history.py` passes with id-shape assertions updated.

## 4. Tool contracts and prompts

- [x] 4.1 Review the tool schema descriptions for the `session` parameters and the `start_session` result text for stale references to the flat id format, and update them — verification: `uv run pytest tests/unit/test_session_history.py` passes and no description mentions the flat `YYYY.MM.DD_HH.MM.SS.mmm` name.
- [x] 4.2 Review `tests/prompts/` (the `groups/session-history.md` Covers blocks and any prompt text exercising the tools) for the changed id shape — verification: `uv run pytest tests/unit/test_prompt_coverage.py` passes.

## 5. Docs

- [x] 5.1 Update `docs/session-history.md`: the journal layout diagram, the naming/liveness bullets, and the id description — verification: `make doc` builds and the documented layout matches the code.
- [x] 5.2 Amend the ADR 0021 liveness bullet in place to the nested `<YYYY.MM.DD>/<HH.MM.SS.mmm>` form (no superseding ADR — the change is not deployed) — verification: `make doc` builds and the ADR text matches the implementation.

## 6. Final gate

- [x] 6.1 Run the full project gate — verification: `make check` passes (install, lint, typecheck, unit tests, doctor).

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- Verify the archived result.