# Design

## Context

See `proposal.md` — Why. The current state that shapes this design:

- `search_packages` dispatches on a closed `scope` enum (`tree`,
  `installed`, `orphans`), typed `str` and validated in the handler
  (decision 2 of `extend-package-search-to-installed`) — an `@`-prefixed
  value passes SDK pre-validation and reaches the handler today, only to be
  rejected as `invalid_scope`.
- The tree scan core (`portage_read._search_tree`) is Portage-free: it takes
  enumeration callbacks and walks every repository's copies, matching the
  pattern against the `category/package` atom or any version's DESCRIPTION.
- Set resolution already exists on the read side of `portage_sets`:
  `SetConfig.getSetAtoms` through `_build_set_registry`, expanding
  `@`-references (what `get_set` reports). Verified on the target host
  2026-12-10: 23 sets; `world` resolves to 633 members including operator
  forms such as `>=sys-apps/baselayout-2`; registry names are bare (no `@`).
- Import direction: `portage_sets` imports from `portage_read`
  (`_PORTAGE_LOCK`, `_build_atom_validator`); the reverse would be circular.
  ADR 0009 sanctions `portage_sets` as the sets adapter, reads included.

## Goals / Non-Goals

**Goals:**

- One parameter (`scope`) carries the set reference; the `@` rule is the only
  new syntax clients learn.
- The set scope reuses the tree scan's pattern semantics, result unit,
  pagination, progress, and cancellation — no new response skeleton beyond
  the `not_in_tree` list.
- Every piece of new logic that can be pure (scope dispatch, membership
  filtering, response shaping) stays unit-testable without Gentoo or
  Portage.

**Non-Goals:**

- Composing set membership with the `installed`/`orphans` scopes (a future
  `set` filter parameter would do that; the `@` syntax here does not foreclose
  it).
- Searching set definitions or set metadata — `get_set` owns membership
  listing; this change adds description-aware search *within* a set.
- Any change to set management (`package-sets`), to the other three scopes,
  or to the read-only contract.

## Decisions

### 1. `scope="@name"` overloading, not a separate `set` parameter

The `@` prefix is Portage's own set syntax (`emerge @world`), so LLM clients
already half-know the convention; one concept stays in one parameter, and the
tool description grows one sentence instead of a parameter interaction
matrix. `scope` is already typed `str` with handler validation, so open
values need no schema change.

Alternatives considered:

- **A separate `set: str | None` filter parameter** — rejected for now: it
  composes more (e.g. installed ∩ set) but adds a second concept whose value
  depends on `scope`, and no current requirement needs the composition. If
  that need lands, a filter parameter can be added without breaking the `@`
  syntax.
- **`Literal["tree", "installed", "orphans"]` plus a set escape hatch** —
  rejected: SDK pre-validation would shadow the handler statuses (the reason
  decision 2 of `extend-package-search-to-installed` keeps `scope` a `str`).

### 2. The set scope is a tree search filtered by the set's resolved members

Candidates are the set's resolved members — references expanded, exactly what
`get_set` reports — and a `(repository, package)` pair is reported when its
package atom is a member and the pair matches per the tree-scope rules. The
pattern keeps matching the tree copy's atom or DESCRIPTION: the same string
universe as `tree`, so "search in a set" means "tree search, narrowed".

The membership filter is applied at phase-1 enumeration of `_search_tree`: a
pair whose package is not a member never reaches `cp_list` or the description
reads. The scan cost is therefore tree-CP enumeration (seconds) plus the
members' description reads — not the whole tree's metadata walk (~157 s cold
on the reference host).

Alternatives considered:

- **Match the pattern against the member atom strings directly** — rejected:
  it loses DESCRIPTION search, the one thing `search_packages` offers that
  `get_set` does not, and yields a result unit that matches no existing
  scope.
- **Resolve members against the installed database** — rejected: a set is a
  list of desired atoms, not installed state; `@world` references packages
  that are not installed, and the installed scope already answers
  "what is installed".

### 3. Composition lives in `portage_sets`; `portage_read` exposes the filter

`portage_sets` gains a read-side entry (e.g. `search_packages_in_set`) that
resolves the set's members and runs the membership-filtered tree scan,
returning matches and absent members as typed results. `portage_read` gains
the membership-filter parameter and tree-CP visibility on its tree-scan
entry. `package_search` keeps dispatch, statuses, and shaping only.

The direction is forced: `portage_sets` already imports from `portage_read`,
so the composed entry cannot live in `portage_read`; and putting the
composition in the tool layer would move Portage-adjacent logic out of the
sanctioned adapters (ADR 0003, audited by `tests/unit/test_portage_boundary.py`).

### 4. Members normalize through `Atom` components, not string parsing

Set members can carry operator, slot, and USE suffixes (verified: `world`
contains `>=sys-apps/baselayout-2`). The facade returns each member as an
`(atom as written, bare category/package)` pair, taken from the `Atom`
object's components — Portage's own parser, robust to every atom form it
accepts. Pattern matching for absent members uses the bare CP (the same
string the tree scope matches); `not_in_tree` entries carry the atom as
written, honest about what the set actually says.

Alternative considered: a pure string parser for the CP — rejected: it
re-implements Portage's atom grammar and drifts from it; the boundary audit
exists precisely so Portage parsing lives in the adapters.

### 5. `not_in_tree` is a separate, complete list — and pattern-aware

Absent members are reported in a new `not_in_tree` list, complete like
`unreadable` (auxiliary lists are not paginated — precedent: both existing
scopes). When a pattern is present, only absent members whose bare CP
matches the pattern are listed — the result answers the query; when the
pattern is omitted (list-all), every absent member is listed. The key
appears only in set-scope responses — including those scopes' error
responses — so the three plain scopes keep byte-identical responses, the
guarantee every earlier search change kept. Entries are
`{"atom", "reason"}` — the member as written, matching the `package-sets`
rejection-entry vocabulary.

Alternative considered: reuse `unreadable` with a "not in any tree" reason —
rejected: absence and unreadable metadata are different events, and the
documented meaning of `unreadable` is metadata-read failure; conflating them
makes the response lie about what went wrong.

### 6. `set_not_found` is a scope-phase error, before pattern compilation

An `@`-scope that resolves to no set is reported as `set_not_found` — the
`package-sets` vocabulary, reused so the tool surface carries one status
name per failure kind — with a reason naming the set and pointing at
`list_sets`. Precedence follows the existing "scope first (it selects the
whole operation)" order: the registry lookup happens before pattern
compilation, so a call with both an unknown set and a bad pattern reports
`set_not_found`. Registry construction is cheap (the expensive parts of set
loading are lazy — ADR 0008's rationale recorded in `portage_sets`), so the
existence check costs nothing measurable; member resolution happens inside
the scan thread (decision 7).

### 7. Resolution and scan run inside the scan thread; locks stay sequential

Resolving `@world` walks profile data and can take a moment, so member
resolution happens inside the blocking facade that `run_scan` executes on
the worker thread — never on the event loop — with a progress message in the
"searching the tree for … in set @world" family. `portage_sets._PORTAGE_LOCK`
serializes registry access; the tree scan then takes its own read path. The
two lock acquisitions are sequential, never nested, so no deadlock path
exists. Cancellation and progress polling reuse the scan runner untouched.

### 8. LLM discoverability is text, not schema

The handler docstring — the client-facing tool description — documents the
`@` rule and cross-references `list_sets` for discovery. The `invalid_scope`
reason teaches the convention (values beginning with `@` are set references;
see `list_sets`); a bare set name like `world` without `@` stays
`invalid_scope` — the conventions promise the domain, not a repair, and
silent widening would make the `@` rule unpredictable.

No new ADR: the scope mechanism itself was introduced as design decisions
(decisions 1–2 of `extend-package-search-to-installed`), not an ADR, and
this change extends it within that pattern. If a future change makes the
open scope family load-bearing — e.g. a merged `"both"` scope — that
decision earns an ADR then.

## Risks / Trade-offs

- [`@world` resolution is slow on profile-heavy hosts] → it runs in the scan
  thread with a progress notification; documented like `get_set`'s note on
  dynamic sets (`preserved-rebuild`, `security` load their data).
- [A set member that does not normalize to a bare CP (globs, malformed
  lines)] → reported explicitly in `not_in_tree` with a reason instead of
  dropped (query-conventions: output hides nothing); an integration test
  seeds a user set with an operator atom to pin normalization.
- [Two registries/trees built per set-scope call] → accepted under the
  scan-per-call strategy (ADR 0008): set construction is cheap, the heavy
  parts are lazy, and results reflect the host as of the call.
- [No snapshot guarantee across pages when a set changes mid-paging] → the
  same guarantee the existing scopes already carry; documented, not hidden.
- [The `not_in_tree` list grows with the set when the pattern is omitted] →
  bounded by set membership (633 members on the reference host); complete by
  design, like `unreadable`.

## Migration Plan

Additive change: the default `scope="tree"` and the three plain scopes are
byte-for-byte unchanged, existing responses keep their shape (the new
`not_in_tree` key appears only for set scopes). No data migration, no
configuration; rollback is reverting the change.