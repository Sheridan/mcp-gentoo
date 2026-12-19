# Tasks

## 1. The shared counter in `news_snapshot.py`

- [x] 1.1 Create `src/mcp_gentoo/news_snapshot.py` with
  `unread_snapshot(*, context)` — the whole duplicated algorithm moved
  verbatim from the two runners: `portage_news.count_news(None)` behind
  `try/except Exception` logging `"unread-news count failed %s: %s"` with
  the context parameter (reproducing both current lines byte-for-byte) and
  returning `NewsSnapshot(UNAVAILABLE, reason=f"the unread-news count
  failed: {exc}")`; a non-`OK` facade status maps to `UNAVAILABLE` with
  `result.reason or _UNAVAILABLE_REASON` (the constant moves here, both
  runner copies die with it); `unread > 0` entries become
  `NewsSnapshotRow`s; `total_unread > 0` yields `UNREAD_NEWS` with the
  total and rows, else `NO_UNREAD_NEWS`. The module docstring names the
  contract: design decision 12's pattern — the never-raise post-success
  news counter shared by the install runner and the sync runner (issue
  #6). Call the facade through the module (`portage_news.count_news`) so
  the existing monkeypatch pattern keeps working. Verification:
  `make typecheck` exits 0 (ruff + mypy strict clean).
- [x] 1.2 Add `tests/unit/test_news_snapshot.py` with the four
  wrapper-mapping tests moved from `tests/unit/test_repo_sync.py` (the
  section at its `--- the _count_news wrapper mapping` marker), adapted
  to call `news_snapshot.unread_snapshot(context="...")` and to monkeypatch
  `portage_news.count_news` exactly as today: unread counts map to
  `UNREAD_NEWS` with quiet repos omitted; zero unread yields
  `NO_UNREAD_NEWS`; a facade failure yields `UNAVAILABLE` with the facade's
  reason; an exception yields `UNAVAILABLE` with the exception text in the
  reason. Verification: `uv run pytest
  tests/unit/test_news_snapshot.py` passes with the four new tests.

## 2. The runners re-plumb onto the shared counter

- [x] 2.1 `install_runner._count_news` becomes a one-line delegation
  `return news_snapshot.unread_snapshot(context="after an install run")`
  with its docstring re-pointed at the shared contract (the
  `_count_news`-mirror wording for `_scan_config_updates` is refreshed the
  same way); drop the algorithm copy, the `_UNAVAILABLE_REASON` constant,
  and the now-unused `portage_news` / `NewsCountStatus` / `NewsSnapshotRow`
  / `NewsSnapshotStatus` imports (keep `NewsSnapshot` for the seam's
  annotation). Verification: `uv run pytest tests/unit/test_install_runner.py
  tests/unit/test_uninstall_runner.py tests/unit/test_depclean_runner.py`
  passes with zero edits to the test files, and `grep -n
  "NewsSnapshotRow\|NewsSnapshotStatus\|NewsCountStatus\|_UNAVAILABLE_REASON"
  src/mcp_gentoo/install_runner.py` finds nothing.
- [x] 2.2 `repo_sync._count_news` becomes a one-line delegation
  `return news_snapshot.unread_snapshot(context="after sync")`; drop the
  algorithm copy, the `_UNAVAILABLE_REASON` constant, and the now-unused
  `portage_news` / `NewsCountStatus` / `NewsSnapshotRow` / `NewsSnapshotStatus`
  imports (keep `NewsSnapshot` and `sync_state`); update the module
  docstring — the post-success crossing now rides behind `news_snapshot`
  — and the `_count_news` docstring; remove the four wrapper-mapping tests
  from `tests/unit/test_repo_sync.py` (they live in `test_news_snapshot.py`
  now; the seam-stub tests stay exactly as they are). Verification:
  `uv run pytest tests/unit/test_repo_sync.py` passes with the stub tests
  untouched, and `grep -n "portage_news\|_UNAVAILABLE_REASON"
  src/mcp_gentoo/repo_sync.py` finds nothing outside docstring prose.
- [x] 2.3 Re-point the docstring reference in
  `src/mcp_gentoo/config_updates.py` — "the `_count_news` contract" names
  the shared `news_snapshot.unread_snapshot` contract instead.
  Verification: `grep -n "_count_news" src/mcp_gentoo/config_updates.py`
  shows only the re-pointed reference, and `uv run pytest
  tests/unit/test_config_updates.py` passes.

## 3. Integration verification

- [x] 3.1 Run the QEMU integration tier — the runners' runtime paths are
  re-plumbed (precedent: issues #1 and #8). Verification: `make qemu_test`
  exits 0.
- [x] 3.2 Full gate after every group lands. Verification: `make check`
  (install, lint, typecheck, unit, doctor) exits 0; `grep -rn "the
  unread-news count could not be taken" src/` shows exactly one definition
  (in `news_snapshot.py`).

No MCP tool is added, renamed, or removed and no tool argument or response
contract changes, so the prompts-review and README tools-section rules do
not apply.

## Workflow follow-up

- Every commit for this work carries a `Refs #6` trailer (github-issue
  workflow); never `Closes #6`/`Fixes #6` in a commit message.
- Archive the change after the review requirements are satisfied — the
  lifecycle commits the archived change and the source edits on the work
  branch, pushes it, and opens the pull request against master; merging
  stays human-only (github-merge skill, under its gates).
- After the push succeeds and the issue state is re-checked, close issue
  #6 with a verification summary (what changed, where, test counts and
  tiers passed) referencing the PR — github-issue skill section 7.