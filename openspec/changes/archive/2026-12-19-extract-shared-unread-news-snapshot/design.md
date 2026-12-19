# Design

## Context

See proposal.md — Why. The current state that shapes the approach:

- `repo_sync._count_news` (`repo_sync.py:84-120`) and
  `install_runner._count_news` (`install_runner.py:468-499`) are the same
  algorithm except for the log context string and the docstring; each also
  carries an identical copy of the `_UNAVAILABLE_REASON` fallback constant
  and imports `NewsCountStatus` / `NewsSnapshotRow` / `NewsSnapshotStatus`
  solely for its copy.
- `NewsSnapshot`, `NewsSnapshotRow`, and `NewsSnapshotStatus` live in
  `sync_state.py`, whose docstring pins the contract: "Plain data the
  runner builds from the news facade … this module stays Portage-free."
- `portage_news.py` is the sanctioned news adapter — one of exactly the
  eleven files the boundary audit
  (`tests/unit/test_portage_boundary.py`) allows to import `portage`. Its
  `portage` imports are lazy, so the module (and everything importing it)
  loads cleanly without Portage.
- The never-raise snapshot-builder precedent:
  `config_updates.build_config_update_snapshot()` — a domain-module
  builder that degrades to `unavailable` with a reason, behind the
  runner's `_scan_config_updates` seam.
- Design decision 12 of `add-package-installation` establishes the seam:
  the count rides behind a replaceable `_count_news` function so the unit
  suite runs without Portage. Five stub sites across four test files
  (`test_install_runner`, `test_uninstall_runner`, `test_depclean_runner`,
  `test_repo_sync`) replace the module-level `_count_news`; four mapping
  tests in `test_repo_sync.py` pin the wrapper's behaviour by monkeypatching
  `portage_news.count_news`.

Constraints: unit tests stay independent of Gentoo and Portage (project
rule); the boundary audit's sanctioned set is fixed; logging stays
stderr-only (ADR 0002).

## Goals / Non-Goals

**Goals:**

- One home for the counter algorithm and the never-raise guarantee, so a
  contract fix lands once (the issue's property).
- Zero observable change: identical snapshots, identical log wording,
  identical failure degradation, identical runner behaviour.
- The replaceable seam stays where the test suite and the documented
  convention expect it: the module-level `_count_news` in each runner.

**Non-Goals:**

- No change to the `count_news` facade contract or the `NewsSnapshot`
  types; no change to where snapshots are recorded (`sync_state` /
  `install_state`).
- No unification of `_scan_config_updates` — the config-updates builder
  has its own contract; only its docstring's reference to "the
  `_count_news` contract" is re-pointed.
- No spec deltas (`skip_specs: true`), no tool-surface changes, no new
  config keys.

## Decisions

1. **The shared counter lives in a new module, `news_snapshot.py`, as
   `unread_snapshot(*, context)`** (the issue's first proposal). It owns
   the whole algorithm — facade call, exception swallow, non-OK mapping,
   row filtering — plus the `_UNAVAILABLE_REASON` fallback, and takes the
   log-context string as its one parameter.
   - *Alternative: a function inside `portage_news.py`* (the issue's
     fallback) — rejected: the adapter would import the `sync_state`
     snapshot vocabulary, inverting the documented "the runner builds the
     snapshot from the news facade" contract and coupling the sanctioned
     adapter to the status tools' data shapes; it would also grow the
     already 1300-line adapter with a non-adapter concern.
   - *Alternative: a pure mapping helper in `sync_state.py`* — rejected:
     `sync_state` must stay Portage-free, so it cannot hold the
     try/except half; splitting only the pure mapping would leave the
     duplicated never-raise wrapper in both callers — exactly the property
     the issue wants in one place.
   - *Alternative: hosting it in `news.py` (the tool layer)* — rejected:
     the runners would import the MCP tool layer, an inversion of the
     current dependency direction.
   - The new module imports `portage_news` (the facade) and `sync_state`
     (the types) — never `portage` itself — so the boundary audit is
     unaffected, and nothing but the two runners imports it, so there is
     no import cycle.
2. **Both runners keep `_count_news` as a one-line delegation** passing
   their own context (`"after an install run"` / `"after sync"`).
   - Rationale: the seam is the codebase's documented convention ("the
     unit suite replaces this" — `_spawn`, `_scan_config_updates`,
     `_enrich_targets`); all five stub sites keep working with zero test
     edits, and the context string stays at the call site, which is where
     the caller's identity lives.
   - *Alternative: drop the seam and call `news_snapshot.unread_snapshot`
     directly from the runner bodies* — rejected: every stub site would
     need retargeting and the runners would lose their clean
     replace-the-counter point; the delegation line is cheap.
3. **Log wording is preserved byte-for-byte**: the shared module logs
   `"unread-news count failed %s: %s"` with the context parameter, so the
   two current lines ("…failed after sync: …" / "…failed after an install
   run: …") reproduce exactly. The exception-path reason
   (`f"the unread-news count failed: {exc}"`) and the non-OK reason
   (`result.reason or _UNAVAILABLE_REASON`) move unchanged.
4. **Tests move, stubs stay**: the four wrapper-mapping tests move from
   `test_repo_sync.py` to a new `test_news_snapshot.py`, monkeypatching
   `portage_news.count_news` exactly as today (unit tests stay
   Portage-free); the seam-stub tests in the runner suites are untouched.
5. **Docstring re-pointing**: `config_updates.py`'s "the `_count_news`
   contract" reference and `repo_sync`'s module docstring (the post-success
   crossing now rides behind `news_snapshot`) name the new home; both
   `_count_news` docstrings describe the delegation.
6. **No ADR**: the decision touches no documented boundary — the
   sanctioned adapter set, the logging handler, and the Portage facade are
   all unchanged — and it is a reversible in-process code move. Recorded
   here per the precedent of `extract-shared-read-window-shape` (issue
   #8), the same class of extraction, which shipped without an ADR.

## Risks / Trade-offs

- [New module becomes a grab-bag for unrelated news helpers] → Scope is
  one function; the module docstring names the contract (the shared
  never-raise counter). A future builder joins only if it shares this
  shape — the config-updates builder deliberately stays separate.
- [Context-string drift if a caller passes a different phrase] → The two
  context strings are pinned in the design and the delegations carry them
  verbatim; drift would be a cosmetic log difference, never a behaviour
  change.
- [`repo_sync` loses its direct facade import — is the Portage-free load
  guarantee affected?] → No: `portage_news` already loads cleanly without
  Portage (lazy imports), and `repo_sync` imports it transitively today;
  `news_snapshot` adds no new load-time dependency on Portage. The module
  docstring is updated to name `news_snapshot` as the crossing point.
- [One more indirection layer for readers] → Accepted: the delegation
  preserves the seam convention and the zero-test-churn property; the
  shared docstring documents the contract in one place instead of two
  near-copies.

## Migration Plan

Not applicable — an in-process refactor with no deployment, config, or
state changes. Rollback is a revert of the single change commit.