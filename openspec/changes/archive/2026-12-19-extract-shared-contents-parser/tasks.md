# Tasks

## 1. The shared line parser in `portage_files.py`

- [x] 1.1 Add `md5: str | None = None` to `ContentsEntry` after `target`,
  rename `_parse_contents_line` to the public `parse_contents_line`, and
  populate `md5` on `obj` records (recovered from the right-split) while
  `dir`/`dev`/`fif`/`sym` keep `None`; update the `parse_contents` call
  site. The legacy stat-tuple detection moves verbatim. Verification:
  `make typecheck` exits 0 (mypy strict) and `grep -rn "_parse_contents_line"
  src/` finds no leftovers.
- [x] 1.2 Update `tests/unit/test_portage_files.py` to the shared record
  shape: import `parse_contents_line` instead of the private name, and add
  the recovered md5 to the three `obj` assertions
  (`test_parse_contents_covers_every_kind`,
  `test_parse_contents_obj_path_may_contain_spaces`,
  `test_parse_contents_line_unit`); the malformed-line logging test stays
  untouched. Verification: `uv run pytest tests/unit/test_portage_files.py`
  passes with zero failures.

## 2. The config-updates adapter consumes the shared parser

- [x] 2.1 Delete `_parse_record` and `_CONTENT_KINDS` from
  `portage_config_updates.py`; rewrite the `owners_from_contents` loop to
  call `portage_files.parse_contents_line`, keep the `obj`/`sym`
  config-claim filter there, and build `OwnedRecord(cpv, kind, md5,
  target)` from each entry; update the module docstring's grammar-mirror
  note to point at the shared parser. Verification:
  `uv run pytest tests/unit/test_portage_config_updates.py` passes with
  zero changes to the test file (the pure-core tests pin the behaviour),
  and `make typecheck` exits 0.

## 3. Documentation

- [x] 3.1 Add one sentence to trap 22 in `docs/portage-api-traps.md`
  noting the grammar is now shared: the owner lookup in
  `portage_config_updates` consumes `portage_files.parse_contents_line`
  instead of keeping a mirror. Verification: `make doc` builds without
  warnings and the trap-22 text names the shared parser.

## 4. Integration verification

- [x] 4.1 Run the QEMU integration tier — runtime code is touched
  (precedent: issue #1). Verification: `make qemu_test` exits 0.
- [x] 4.2 Full gate after all groups land. Verification: `make check`
  (install, lint, typecheck, unit, doctor) exits 0.

No MCP tool is added, renamed, or removed and no tool's arguments or
response contract changes, so the prompts/README tasks of the project
rules do not apply (design.md, Non-Goals).

## Workflow follow-up

- Every commit for this work carries a `Refs #9` trailer (github-issue
  workflow); never `Closes #9`/`Fixes #9` in a commit message.
- Integrate through a pull request only on explicit operator request
  (github-merge skill, under its gates).
- After the push succeeds and the issue state is re-checked, close issue
  #9 with a verification summary (what changed, where, test counts and
  tiers passed) per the github-issue workflow.
- Archive the change after the review requirements are satisfied.