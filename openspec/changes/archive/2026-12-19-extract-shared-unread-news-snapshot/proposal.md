# Proposal

## Why

Issue #6: `install_runner._count_news` and `repo_sync._count_news` are the
same algorithm character-for-character — call the `portage_news.count_news`
facade, swallow any exception into an `UNAVAILABLE` snapshot, map a non-`OK`
facade status to `UNAVAILABLE`, filter counts to `unread > 0` rows, and
return `UNREAD_NEWS` or `NO_UNREAD_NEWS` — differing only in the log
message's context string ("after sync" vs "after an install run"). Each also
carries its own copy of the same `_UNAVAILABLE_REASON` fallback constant.
The mirror is intentional (design decision 12's pattern: a failed count
never takes the runner/sync thread down), but the never-raise guarantee and
the mapping now live in two places, so any contract fix must land twice —
and can drift. Unifying the implementation keeps that property in one place.

## What Changes

- Add `src/mcp_gentoo/news_snapshot.py` with one shared counter,
  `unread_snapshot(*, context)`: the whole duplicated algorithm — facade
  call, exception swallow, status mapping, row filtering — parameterized by
  the log-context string, and the single home of the `_UNAVAILABLE_REASON`
  fallback. The never-raise guarantee is identical: a failed count is logged
  to stderr and degrades to `UNAVAILABLE` with a reason, never raised.
- Re-plumb both runners onto it: `install_runner._count_news` and
  `repo_sync._count_news` become one-line delegations passing their own
  context ("after an install run" / "after sync"), keeping the replaceable
  seam the unit suite stubs. Their copies of the algorithm, of
  `_UNAVAILABLE_REASON`, and of the now-unused `portage_news` /
  `NewsCountStatus` / `NewsSnapshotRow` / `NewsSnapshotStatus` imports are
  dropped.
- Move the four wrapper-mapping unit tests from `tests/unit/test_repo_sync.py`
  to a new `tests/unit/test_news_snapshot.py` covering the shared function
  (unread mapping, zero-unread, facade failure, exception) — the seam-stub
  tests in the runner suites stay exactly as they are.
- Update the docstring references to the contract: `config_updates.py`
  ("the `_count_news` contract"), the `repo_sync` module docstring (the
  post-success crossing now rides behind `news_snapshot`), and both
  `_count_news` docstrings.

No spec-level behaviour changes: pure refactor, `skip_specs: true`. The
observable contract is pinned by specs and is unchanged — `repositories`
("After a successful sync the server reports unread news") and
`package-installation` ("Completed status carries merged packages and a
news snapshot") describe the snapshot's status/rows/reason behaviour, which
this change preserves exactly (checked both specs in full; no spec pins the
implementation seam or the log wording). No MCP tool is added, renamed, or
removed; no tool argument or response contract changes — no prompts/README
tasks.

## Capabilities

### New Capabilities

None — pure refactor.

### Modified Capabilities

None — the `repositories` and `package-installation` requirements above are
unchanged; `skip_specs: true` is declared in `.openspec.yaml`.

## Impact

- **Code**: new `src/mcp_gentoo/news_snapshot.py`; edits to
  `src/mcp_gentoo/install_runner.py`, `src/mcp_gentoo/repo_sync.py`,
  `src/mcp_gentoo/config_updates.py` (docstring only).
- **Tests**: new `tests/unit/test_news_snapshot.py`; four mapping tests
  removed from `tests/unit/test_repo_sync.py`; zero edits to the other
  runner suites (their `_count_news` stubs keep working).
- **Conventions**: Portage access stays behind the sanctioned
  `portage_news` facade — the new module imports the facade, not `portage`,
  so the boundary audit (`tests/unit/test_portage_boundary.py`) is
  unaffected; `repo_sync` loses its direct facade import entirely. Logging
  stays stderr-only (ADR 0002): the failure line keeps its exact current
  wording via the shared module's parameterized format. Unit tests stay
  independent of Portage.
- **No environment constraints discovered**: no host verification needed —
  the change is pure in-process code movement; nothing new touches the
  target host, configuration, deployment, or secrets.