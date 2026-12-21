# Tasks

## 1. Session instruction wording (`session_history.py`)

- [x] 1.1 Replace the `_INSTRUCTIONS` constant with the canonical text from
  design decision 1. Verification:
  `uv run pytest tests/unit/test_session_history.py::test_start_session_returns_the_id_and_the_duty`
  passes — the pinned substrings (session id, `add_session_comment`,
  `close_session`, "whole request") all survive in the new text.
- [x] 1.2 Extend that test (`tests/unit/test_session_history.py`) to pin the
  new promises: assert `"never write journal files" in instructions` and
  `"new session" in instructions`. Verification: the test passes; the
  assertions match the design text verbatim, so a revert of the wording
  fails them.
- [x] 1.3 Update the `_INSTRUCTIONS` module-docstring note: keep the
  decision-8 history, add a second-revision paragraph recording the move
  from "fully fulfilled" to the observable completion-report trigger,
  pointing at this change. Verification: the note describes both revisions;
  `grep -c "fully fulfilled" src/mcp_gentoo/session_history.py` returns 0.

## 2. Tool-description docstrings (`session_history.py`)

- [x] 2.1 Update the `handle_start_session` docstring body to the design
  text; its first sentence stays byte-identical. Verification: `git diff`
  shows the first line unchanged and `git diff --stat README.md` is empty
  (the catalog mirrors first sentences).
- [x] 2.2 Update the `handle_close_session` docstring body to the design
  text; its first sentence stays byte-identical. Verification: same as
  2.1.
- [x] 2.3 Run the session tests. Verification:
  `uv run pytest tests/unit/test_session_history.py tests/integration/test_session_history.py`
  passes (the integration test pins `add_session_comment` and
  `close_session` in the instructions — both survive).

## 3. Cleanup hint (`source_extraction.py`, `package_source_extraction.py`)

- [x] 3.1 Rewrite the `build_cleanup_hint` return string to the canonical
  wording from design decision 2 (report-moment anchor, "leaving them in
  place is harmless"); update its docstring to match. Verification:
  `uv run pytest tests/unit/test_source_extraction.py` passes — the
  "delete_path" and "/tmp"/scratch assertions survive.
- [x] 3.2 Add an assertion pinning the new promise in the existing hint
  test: `assert "harmless" in outcome.cleanup_hint`. Verification: the test
  passes.
- [x] 3.3 Update the "**Cleanup obligation:**" paragraph in the
  `package_source_extraction.py` docstring to mirror the new hint.
  Verification: `grep -rn "when you are done reading" src/` returns 0.

## 4. Install-in-progress reason (`install_state.py`)

- [x] 4.1 Drop ", or wait for it to finish" from
  `INSTALL_IN_PROGRESS_REASON`. Verification:
  `grep -rn "wait for it to finish" src/` returns 0 and
  `uv run pytest tests/unit/test_package_install.py` passes.

## 5. Manual prompts

- [x] 5.1 Fix `tests/prompts/groups/session-history.md` scenario 2 per
  design decision 4: the second-start attempt moves before the close (the
  garbled sentence hid an ordering bug — observation 4 expects
  `session_already_active`, reachable only while the first session is
  open); swap observations 3 and 4 if the list reads better in execution
  order. Verification:
  `uv run pytest tests/unit/test_prompt_coverage.py` passes (the `Covers:`
  block is untouched), and all four observations are reachable in the new
  order.
- [x] 5.2 Review `tests/prompts/` for references to the changed texts
  (global.md scenario 18's "instruction text", the package-source-extraction
  prompts' cleanup mentions). Verification: no prompt quotes the old
  criterion or the old cleanup wording; `test_prompt_coverage.py` passes.

## 6. Docs

- [x] 6.1 Sync the `start_session`/`close_session` bullets in
  `docs/session-history.md` to the new criterion (design decision 5).
  Verification: `grep -rn "fully fulfilled" docs/` returns 0 and
  `make doc` builds.

## 7. Full check

- [x] 7.1 Run the full gate. Verification: `make check` passes (ruff, mypy
  strict, unit tests, prompt coverage) — exit code 0.