# Tasks

## 1. The shared helpers in `text_modes.py`

- [x] 1.1 Add `mode_shape(mode)` (seeds the five mode keys, plus
  `first_line`/`last_line`/`more_before` in range mode) and
  `resolve_read_window(mode, lines, start_line)` (resolves an omitted
  `lines` via `resolve_head_tail_lines`, runs `require_read_window`,
  returns `(lines, refusal | None)`); import `require_read_window` from
  `query_args` and extend the module docstring to name the envelope
  helpers. Verification: `make typecheck` exits 0 and
  `uv run pytest tests/unit/test_text_modes.py` passes with the existing
  tests untouched.
- [x] 1.2 Add unit tests for both helpers to `test_text_modes.py`:
  `mode_shape` seeds exactly the five base keys in `full`/`head`/`tail`,
  adds the three range keys only in `range`, and returns a fresh dict per
  call; `resolve_read_window` resolves a `None` `lines` from the
  configured default (monkeypatched `HEAD_TAIL_LINES`), returns
  `(lines, None)` in-domain, and returns the `invalid_chunk` refusal for
  a bad mode, `lines < 1`, a missing `start_line` in range mode, and a
  `start_line` outside range mode. Verification:
  `uv run pytest tests/unit/test_text_modes.py` passes with the new tests.

## 2. `url_fetch` consumes the helpers

- [x] 2.1 `_base_shape` delegates the fragment to `mode_shape` (its
  own keys and order stay); the handler preamble becomes
  `resolve_read_window` with the same bare-refusal return. Verification:
  `uv run pytest tests/unit/test_url_fetch.py` passes with zero edits to
  the test file — responses keep every key and value (the key-set test
  is a subset assertion).

## 3. `package_documentation` consumes the helpers

- [x] 3.1 Add the private `_reader_shape(path, mode)` built on
  `mode_shape`; both `handle_read_package_documentation` and
  `_read_doc_sync` seed through it (killing the in-file double copy); the
  handler preamble becomes `resolve_read_window`. Verification:
  `uv run pytest tests/unit/test_package_documentation.py` passes with
  zero test edits, and `grep -n '"line_truncated"'
  src/mcp_gentoo/package_documentation.py` shows no inline seed left —
  only the helper's.

## 4. `session_history` aligns on the shared contract

- [x] 4.1 Seed the shape through `mode_shape` (so `line_truncated` is
  present for every status) and replace the inline slicing with
  `slice_text`, popping `reason` and assembling the ok response the way
  `_read_doc_sync` does; update the handler docstring — the Returns
  section gains `line_truncated`, the mode paragraph gains the
  over-long-lines sentence its sibling tools carry. Verification:
  `make typecheck` exits 0 and `grep -n "splitlines"
  src/mcp_gentoo/session_history.py` finds no inline slicing left.
- [x] 4.2 Update `test_session_history.py` to the aligned semantics:
  the full-mode test asserts `lines_returned is None` and
  `line_truncated is False`; the range-past-the-end test gains
  `first_line == start_line`; a new test writes a comment with a line
  over the configured per-line cap (the existing `fs_io` cap-bridge
  monkeypatch pattern from `test_text_modes.py`) and asserts the line
  comes back capped with `line_truncated` true. Verification:
  `uv run pytest tests/unit/test_session_history.py` passes.

## 5. Prompt review (project rule: response-contract change)

- [x] 5.1 Review `tests/prompts/` for stale `get_session_comment`
  descriptions (the Covers blocks and the prompt text that exercises the
  tool — `groups/session-history.md`, `read-only.md`, `global.md`); the
  existing "the read tool's modes" wording stays true, so update only
  what the alignment actually stales. Verification:
  `uv run pytest tests/unit/test_prompt_coverage.py` passes.

## 6. Integration verification

- [x] 6.1 Run the QEMU integration tier — runtime behaviour is touched
  (precedent: issues #1 and #9). Verification: `make qemu_test` exits 0.
- [x] 6.2 Full gate after every group lands. Verification: `make check`
  (install, lint, typecheck, unit, doctor) exits 0.

No MCP tool is added, renamed, or removed, so the README tools-section
regeneration rule does not apply; the prompts-review rule does (group
5), because `get_session_comment`'s response contract changes slightly.

## Workflow follow-up

- Every commit for this work carries a `Refs #8` trailer (github-issue
  workflow); never `Closes #8`/`Fixes #8` in a commit message.
- Integrate through a pull request only on explicit operator request
  (github-merge skill, under its gates).
- After the merge lands and the issue state is re-checked, close issue
  #8 with a verification summary (what changed, where, test counts and
  tiers passed) referencing the PR and the merge commit — the issue #9
  precedent.
- Archive the change after the review requirements are satisfied.
