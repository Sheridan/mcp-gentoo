# Design

## Context

See proposal.md — Why. The current state that shapes the approach:

- `query_args.py` owns the pagination domain: `INVALID_PAGE`,
  `resolve_default_limit` (the ADR 0033 bridge — raises when
  unconfigured, a server fault never a refusal), and `require_page`
  (returns `(INVALID_PAGE, reason) | None`). The module docstring
  states the convention: the helpers **return** the rejection so the
  calling handler shapes it into its own response convention.
- The five-line preamble is restated at 20 `require_page` sites in 15
  handler modules, in three shapes:
  - **17 adjacent sites** — the resolve pair and the check sit
    together at (or near) the top of the handler; the preamble
    collapses to guard + return.
  - **2 deferred sites** — the resolve happens early because earlier
    refusals echo the resolved `limit` or carry it in their shape, and
    those refusals must win precedence: `file_tools.handle_list_directory`
    (path refusal precedes the page check) and
    `package_search.handle_search_packages` (set-scope branch, scope and
    pattern refusals precede it — design decision 6 of
    `extend-package-search-to-sets`).
  - **1 check-only site** — `package_search._search_set_scope` receives
    an already-resolved `int` and checks at its own position (set
    existence → pattern → page).
- The merged precedent `text_modes.resolve_read_window`
  (2026-12-19, `extract-shared-read-window-shape`) established the
  tuple-form preamble guard for the sibling domain: resolve the omitted
  value, run the domain check, return `(resolved, refusal | None)`;
  the caller shapes the bare payload.
- Observable behaviour is test-pinned per module: refusal strings,
  refusal precedence, and the `limit` echo — including
  `use_flags`, whose two preambles sit mid-function and whose earlier
  `invalid_flag`/`invalid_atom`/`invalid_pattern` refusals echo the
  **raw** (possibly `None`) `limit`, and `package_files`, whose refusal
  is the full-shape `_page_refusal(package, offset, limit, refusal)`
  consuming the refusal **tuple**.

Constraints: unit tests stay independent of Gentoo and Portage (project
rule); no new config keys — the default page size stays
`[query].default_limit` (ADR 0033).

## Goals / Non-Goals

**Goals:**

- One home for the resolve-and-check preamble, so a future change to
  the default-limit resolution or the refusal shape lands once instead
  of twenty times.
- Zero observable change: identical refusal strings, precedence, and
  `limit` echoes — byte-identical behaviour.

**Non-Goals:**

- The portage-layer defensive default resolution (`portage_news.py`,
  `portage_sets.py`) — internal-call safety nets, not handler
  preambles; the issue's module list excludes them.
- No spec changes (`skip_specs: true`), no tool-surface changes, no
  new config keys, no ADR (decision 7 explains why none is
  load-bearing).

## Decisions

1. **`query_args.resolve_page(offset, limit) -> tuple[int, tuple[str, str] | None]`**
   — resolves an omitted `limit` via `resolve_default_limit`, runs
   `require_page` over the resolved pair, and returns
   `(resolved_limit, refusal | None)`. The tuple form follows the merged
   `resolve_read_window` precedent, **not** the issue's payload-form
   `page_gate` sketch.
   *Alternatives considered:* (a) payload form returning a
   ready-to-return `{"status", "reason"}` dict — `package_files`'
   `_page_refusal` consumes the `(status, reason)` tuple to build the
   full-shape refusal (a payload would have to be destructured back),
   and the deferred sites hold the tuple naturally; (b) a decorator —
   rejected by the issue itself, and it would hide control flow at
   sites with heterogeneous precedence; (c) the issue's `page_gate`
   name — `resolve_page` is symmetric with `resolve_read_window`: both
   resolve a default and run the domain check.

2. **The guard accepts `limit: int | None`; a non-`None` value passes
   through resolution unchanged.** One function serves all three site
   shapes — adjacent resolve+check, deferred check, and check-only with
   an already-resolved limit. Mirrors `resolve_read_window(mode, lines:
   int | None, ...)`.

3. **Placement rule: the guard call replaces the resolve pair exactly
   where it sits today, and the refusal return stays exactly where the
   check sits today.** No hoisting, no reordering — the observable
   behaviour is preserved by construction:
   - `handle_list_directory`: the guard runs at the resolve position
     (the shape seeds the resolved `limit`), the refusal return stays
     after `validate_path` — the path refusal still wins.
   - `handle_search_packages`: the guard runs at the resolve position
     (the scope/pattern refusals and the set-scope delegation echo the
     resolved `limit`), the refusal return stays at the current check
     position — scope and pattern refusals still win.
   - `use_flags` (both handlers): the preamble is mid-function; the
     guard replaces it in place — hoisting it above the earlier
     refusals would change their raw-`limit` echo.
   *Alternative considered:* hoist the guard to the handler top with an
   immediate return — simpler at the 17 adjacent sites, but it inverts
   precedence at the 2 deferred sites and changes the echo at 2 more;
   the held-refusal local at those sites is the price of
   byte-identical behaviour.

4. **`package_files` keeps `_page_refusal(package, offset, limit,
   refusal)`** — the guard's tuple feeds it directly; the full-shape
   refusal is unchanged.

5. **The portage-layer resolution stays** (`portage_news.py`,
   `portage_sets.py`): it resolves `None` for internal callers that
   pass it through — a different layer with a different concern.

6. **Test strategy follows the house pattern.** Guard unit tests land
   in `test_query_args.py` (pure, host-runnable, monkeypatched
   `CONFIGURED_DEFAULT_LIMIT`); the per-module `invalid_page` tests are
   the regression gate and must pass with **zero test edits** — they
   pin the refusal strings, precedence, and echoes. The QEMU tier runs
   because fifteen runtime modules are touched (precedent:
   `extract-shared-read-window-shape`).

7. **No ADR.** Reversible code organisation inside an existing module:
   no new boundary, no Portage surface, no environment constraint, no
   config key — the same rationale `extract-shared-read-window-shape`
   (decision 6) and `extract-shared-contents-parser` recorded.

## Risks / Trade-offs

- [Twenty mechanical edits across fifteen modules; a misplaced guard
  could invert refusal precedence or change a `limit` echo] → the
  placement rule (decision 3) pins guard and return to their current
  positions; the per-module tests pin precedence and echo and must pass
  unedited; `make check` gates every group.
- [The guard hides the unconfigured-default `RuntimeError`] → no
  change: `resolve_default_limit` raises identically inside it — a
  server fault, never a refusal (ADR 0033); the existing fault test
  stays valid.
- [`package_search` calls the guard twice per request (handler +
  `_search_set_scope`)] → accepted: the pass-through is pure integer
  comparison; the set-scope precedence (set existence → pattern →
  page) is covered by tests.
- [Trade-off: `refusal[0]`/`refusal[1]` indexing stays at call sites] →
  the existing tuple convention, identical to the three
  `resolve_read_window` call sites and every current `require_page`
  site.

## Migration Plan

Not applicable — no deployment or data. The change lands on the work
branch through the normal PR flow (docs/git-workflow.md); rollback is a
revert of the branch commits.