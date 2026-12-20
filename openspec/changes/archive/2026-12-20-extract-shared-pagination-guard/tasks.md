# Tasks

## 1. The guard in `query_args.py`

- [x] 1.1 Add `resolve_page(offset, limit)` next to `require_page`
  (resolves an omitted `limit` via `resolve_default_limit`, runs
  `require_page` over the resolved pair, returns
  `(resolved_limit, refusal | None)`; a non-`None` `limit` passes
  through); extend the module docstring's pagination bullet to name the
  guard. Verification: `make typecheck` exits 0 and
  `uv run pytest tests/unit/test_query_args.py` passes with the
  existing tests untouched.
- [x] 1.2 Add guard unit tests to `test_query_args.py`: a `None`
  `limit` resolves from the monkeypatched `CONFIGURED_DEFAULT_LIMIT`
  and returns `(default, None)` in-domain; an explicit in-domain `int`
  passes through as `(limit, None)`; a negative offset and a zero or
  negative limit each return `(limit, (INVALID_PAGE, reason))` with the
  exact reason strings; an unconfigured default propagates
  `RuntimeError`. Verification:
  `uv run pytest tests/unit/test_query_args.py` passes with the new
  tests.

## 2. Re-plumb the adjacent sites (design decision 3: guard at the
resolve position, refusal return at the check position)

- [x] 2.1 Package-domain modules — `handle_depclean_status`
  (`package_depclean.py`), `handle_get_package_documentation`
  (`package_documentation.py`), `handle_list_package_files`
  (`package_files.py`, keeps `_page_refusal` consuming the tuple),
  `handle_package_install_history` and `handle_package_uninstall_history`
  (`package_history.py`), `handle_get_set` (`package_sets.py`),
  `handle_uninstall_packages_check` and `handle_uninstall_status`
  (`package_uninstall.py`): the guard replaces the resolve+check pair
  in place; the bare refusal return stays. Verification:
  `uv run pytest tests/unit/test_package_depclean.py
  tests/unit/test_package_documentation.py
  tests/unit/test_package_files.py tests/unit/test_package_history.py
  tests/unit/test_package_sets.py tests/unit/test_package_uninstall.py`
  passes with zero test edits.
- [x] 2.2 Remaining adjacent sites — `handle_list_config_files_updates`
  (`config_updates.py`), `handle_search_status` (`file_search.py`),
  `handle_list_mounts` (`file_tools.py`), `handle_list_news`
  (`news.py`), `handle_list_profiles` (`profiles.py`),
  `handle_list_available_repositories` (`repositories.py`),
  `handle_list_sessions` (`session_history.py`): same in-place
  replacement; the resolved `limit` keeps feeding every response echo
  and shape. Verification: `uv run pytest
  tests/unit/test_config_updates.py tests/unit/test_file_search.py
  tests/unit/test_file_tools.py tests/unit/test_news.py
  tests/unit/test_profiles.py tests/unit/test_repositories.py
  tests/unit/test_session_history.py` passes with zero test edits.
- [x] 2.3 `use_flags.py` — `handle_find_packages_using_use_flag` and
  `handle_list_use_flags`: the preamble is mid-function; the guard
  replaces it exactly in place — no hoisting, because the earlier
  `invalid_flag`/`invalid_atom`/`invalid_pattern` refusals echo the
  raw (possibly `None`) `limit`. Verification:
  `uv run pytest tests/unit/test_use_flags.py` passes with zero test
  edits.

## 3. Re-plumb the deferred-check sites (refusal held until the
current check position — precedence preserved)

- [x] 3.1 `file_tools.handle_list_directory`: the guard runs at the
  resolve position (the shape seeds the resolved `limit`), the
  `validate_path` refusal — which carries the shape — still wins, and
  the held refusal returns at the current check position after it.
  Verification: `uv run pytest tests/unit/test_file_tools.py` passes
  with zero test edits.
- [x] 3.2 `package_search.handle_search_packages`: the guard runs at
  the resolve position (the scope and pattern refusals and the
  set-scope delegation echo the resolved `limit`), and the held refusal
  returns at the current check position — `invalid_scope` and
  `invalid_pattern` still win. `_search_set_scope`: the guard runs at
  its check position with the passed `int` (pass-through), keeping the
  set-existence → pattern → page order. Verification:
  `uv run pytest tests/unit/test_package_search.py` passes with zero
  test edits.

## 4. Integration verification

- [x] 4.1 Grep check — `require_page(` under `src/` appears only in
  `query_args.py` (the definition and the use inside `resolve_page`),
  and handler-level `resolve_default_limit()` calls remain only in
  `portage_news.py` and `portage_sets.py` (out of scope, design
  decision 5). Verification: the grep output matches exactly that.
- [x] 4.2 Full gate. Verification: `make check` (install, lint,
  typecheck, unit, doctor) exits 0.
- [x] 4.3 QEMU integration tier — fifteen runtime modules are touched
  (precedent: `extract-shared-read-window-shape` ran the tier; the
  golden image is present at `.qemu/golden.qcow2`). Verification:
  `make qemu_test` exits 0.

No MCP tool is added, renamed, or removed, and no tool's arguments or
response contract change (byte-identical behaviour), so the prompts-review
and README tools-section rules of the project rules do not apply.

## Workflow follow-up

- Every commit for this work carries a `Refs #13` trailer
  (github-issue workflow); never `Closes #13`/`Fixes #13` in a commit
  message.
- Integrate through a pull request only on explicit operator request
  (github-merge skill, under its gates).
- After the merge lands and the issue state is re-checked, close issue
  #13 with a verification summary (what changed, where, test counts
  and tiers passed) referencing the PR and the merge commit — the
  issue #9 precedent.
- Archive the change after the review requirements are satisfied.