# Design

## Context

See proposal.md — Why, and the verified environment facts. The shaping facts for
how:

- `search_packages` today walks the repository tree only: `portage_read.
  search_packages` opens `portdb`, iterates `portdb.porttrees`, and per
  repository reads each version's `DESCRIPTION` (`_search_tree`). The result
  unit is the `(repository, package)` pair (`SearchMatch`), ordered by
  `(package, repository)`.
- The installed database is already reachable through the typed facade:
  `_build_vardb(settings)` returns `vardbapi(settings=settings)` (trap 7: the
  settings binding is a keyword), and `inspect_package` already reads it via
  `vardb.cpv_exists(cpv)`. Verified live this host (Portage 3.0.83):
  `vardb.cpv_all()` → 2,172 installed CPVs, `vardb.cp_all()` → 2,065 packages,
  `vardb.cp_list(cp)` and `vardb.aux_get(cpv, ("DESCRIPTION",))` work, and
  reading every installed `DESCRIPTION` takes ~0.5 s. `vartree` exposes **no**
  repository-attribution surface.
- Orphans verified this host: **85 installed CPVs are absent from every
  configured tree**, spread over **67 packages** — 1 whole-package orphan and 66
  packages that are in a tree but carry orphan versions. The tree-CPV set (union
  of `portdb.cp_list` over all repositories) enumerates in ~1.2 s.
- The scan-handler pattern is established: `package_search.handle_search_packages`
  compiles the pattern, runs the blocking facade call on a worker thread via
  `scan_runner.run_scan` (progress forwarding + cooperative abort), and shapes
  the response. The fault-tolerant `aux_get` wrapper (`_build_aux_get`) turns
  `PortageKeyError`/`CorruptionKeyError` into `None` (unreadable) entries.
- SDK fact verified in `.venv` (`mcp/server/mcpserver/tools/base.py`): the SDK
  validates every tool argument against a pydantic model **before** the handler
  runs; a validation failure becomes a generic `ToolError`, never the handler's
  return value.

## Goals / Non-Goals

**Goals:**

- Let `search_packages` search the installed database and orphans as well as the
  tree, via one optional `scope` parameter (`tree`/`installed`/`orphans`), with
  the default (`tree`) behaviour unchanged.
- Make `pattern` optional: omitted → list every package in the selected scope.
- The installed/orphans scans live in the typed facade with Portage-free cores,
  so the unit suite exercises them with fakes and real-Portage coverage stays in
  `tests/integration` (the module's established split).
- Reuse the existing scan-handler machinery, pagination, ordering, unreadable
  reporting, and read-only guarantees; add no new index, cache, or warm-up.

**Non-Goals:**

- No `scope="both"` (searching tree and installed in one call) — a future
  extension; this change offers the three scopes as distinct selections.
- No repository attribution for installed/orphans entries — `vartree` cannot
  provide it (verified), and orphans have none; inventing it would be dishonest.
- No search over installed `metadata.xml`/USE-flag descriptions — "description"
  stays the ebuild `DESCRIPTION`, as in the tree scope.
- No warm-up or index for the installed/orphans scans — at ~0.5 s they need
  neither (ADR 0008's per-call scan stays the architecture).
- No new ADR: the architecture (typed facade, per-call scan, scan-runner) is
  unchanged from ADR 0003/0008; the scope parameter, the orphans semantics, and
  the result unit are tool-level behaviour recorded here, in the `package-search`
  spec, and in `docs/package-search.md` — the `add-package-search` precedent.

## Decisions

### 1. A `scope` parameter on the existing tool, not new tools

The search operation, pattern grammar, pagination, and read-only contract are
identical across the three data sources; only the source and the result unit
differ. Extending `search_packages` with `scope: str = "tree"` keeps one tool,
one response skeleton, and one set of query-conventions, and the default leaves
every existing call byte-for-byte as today.

Alternatives considered:

- **Separate `search_installed_packages` / `search_orphan_packages` tools** —
  rejected: duplicates the pattern grammar, pagination, progress/abort handler,
  and docs for a difference that is one parameter; the MCP client surface grows
  for no new capability.
- **An `installed: bool` filter** — rejected: less expressive than named scopes,
  cannot express orphans, not extensible to a future `"both"`, and a boolean
  reads as "also include installed" rather than "search the installed database".

### 2. `scope` is typed `str`, validated in the handler; `invalid_scope` carries `valid_scopes`

The handler validates `scope in {"tree", "installed", "orphans"}` and returns
`invalid_scope` with a reason **and a `valid_scopes` list**
(`["tree", "installed", "orphans"]`) for anything else. Typing the parameter
`str` (not `Literal[...]`) is deliberate: the SDK builds a pydantic model from
the signature and validates arguments **before** the handler runs (verified in
`tools/base.py`), so a `Literal` field would reject an out-of-domain value with a
generic `ToolError` and the `invalid_scope` status would be unreachable. Keeping
validation in the handler preserves the project's "concrete status plus an
LLM-readable reason, never a silent correction" contract — the same shape as
`invalid_pattern`/`invalid_atom`/`invalid_flag`. The structured `valid_scopes`
field (not just prose in `reason`) lets a client correct the call without parsing
text; the allowed values are also documented in the handler docstring, which is
the client-facing tool description.

Alternatives considered:

- **`Literal["tree", "installed", "orphans"]`** — rejected: SDK pre-validation
  would shadow the `invalid_scope` status with a pydantic error dump.
- **`valid_scopes` only inside the `reason` string** — rejected: a structured
  field is machine-readable and unambiguous.

Validation order in the handler: `scope` first (it selects the whole operation),
then pattern compilation (`invalid_pattern`), then pagination (`_require_page`).
An invalid `scope` is reported before any pattern or page check.

### 3. The installed scan reads the vdb directly; the orphans scan cross-references the tree

The installed scope enumerates `vardb.cpv_all()` and reads each installed
version's `DESCRIPTION` from the vdb. It does **not** filter the tree scan by
"installed": the 85 orphan CPVs on this host are in no configured tree, so a tree
filter would silently drop exactly the packages this change exists to reach.

The orphans scope additionally enumerates the tree-CPV set (union of
`portdb.cp_list` over all repositories) and reports `installed_cpvs − tree_cpvs`,
grouped by package. A package appears when it has **at least one** orphan version,
and its reported `versions` are exactly its orphan versions. This is
version-level granularity: a package-level-only definition ("the package is in no
tree") would report just the 1 whole-package orphan on this host and miss the 66
packages that carry orphan versions — the user asked for both.

Alternatives considered:

- **Tree scan with an `installed_only` filter** — rejected: misses orphan
  installed packages and conflates "available and installed" with "installed".
- **Package-level orphan definition** — rejected: reports 1 package here instead
  of the 67 that have any orphan version.
- **Union of tree + installed** — out of scope (Non-Goal).

### 4. `pattern` is optional; omitted lists every package in the scope

The handler types `pattern: str | None = None`. When `None`, no compilation or
matching happens: the facade enumerates the scope and reports every package, and
the scan core skips `DESCRIPTION` reads entirely (there is nothing to match), so
a list-all call costs about the enumeration (~0.5 s for the vdb) rather than the
full metadata walk, and its `unreadable` list is empty. When present, the pattern
is compiled (`invalid_pattern` on failure) and matched within the scope exactly
as before. This applies to all three scopes — `tree` list-all enumerates every
`(repository, package)` pair without description reads.

Alternatives considered:

- **Treat an omitted pattern as match-everything and still read descriptions** —
  rejected: identical results, strictly more I/O, and a non-empty `unreadable`
  list for a call that matched nothing.
- **Require the caller to pass `.*` to list all** — rejected: pushes a regex idiom
  onto the client and still pays the description reads.

### 5. The installed/orphans result unit is `{package, versions}` — no repository

Each installed/orphans entry carries the `package` atom and its `versions`. For
`installed`, `versions` are all of the package's installed versions; for
`orphans`, `versions` are exactly the package's orphan versions. Both are full
CPVs (`category/package-version`), sorted by Gentoo version semantics, oldest
first — the same ordering and representation `inspect_package` uses for
`VersionInfo.cpv`. No entry carries a `repository`: `vartree` exposes no
repository-attribution API (verified), and orphans have no repository to name — a
field that is often `null` or wrong would violate "tool output hides nothing" /
"identify the source". The `scope` echo on the response identifies the source.

A package matches (when a pattern is present) when the pattern matches its atom
or the `DESCRIPTION` of any relevant version — for `installed`, any installed
version; for `orphans`, any orphan version. Once it matches, the relevant versions
are listed (the match is a package-level fact; the versions are the reported
state).

Alternatives considered:

- **`(repository, package)` like the tree** — rejected: no honest repository is
  available for installed packages.
- **Version strings instead of full CPVs** — rejected: ambiguous without the
  package context and inconsistent with `inspect_package`'s CPV representation.
- **Only the versions whose description matched** — rejected: hides the rest of
  the package's state and makes the entry depend on which field matched; the
  package is the unit.

### 6. Dedicated facade entry points and Portage-free scan cores

New `portage_read` entry points wrap Portage-free cores, following the module's
established split (unit tests drive the cores with fakes). All take
`pattern: re.Pattern | None` (None = list all, decision 4):

- `search_installed_packages(pattern, *, progress, should_abort) ->
  InstalledSearchResult` wraps `_search_vdb` (injected handles: `cpv_all`, a
  fault-tolerant `read_description`, `split_cpv`, `cpv_sort_key`).
- `search_orphan_packages(pattern, *, progress, should_abort) ->
  InstalledSearchResult` wraps `_search_orphans` (the same handles plus an
  injected `tree_cpvs` set for the cross-reference).

The existing tree entry point `search_packages` gains the same `pattern:
re.Pattern | None` convention: `None` enumerates every `(repository, package)`
pair without description reads. Its `_search_tree` match path is otherwise
unchanged.

New types in `portage_read.py`, reusing what fits:

- `InstalledSearchMatch(package: str, versions: tuple[str, ...])` — the entry
  (shared by installed and orphans).
- `InstalledSearchResult(status, matches, unreadable, reason)` — mirrors
  `SearchResult` (shared by installed and orphans).
- Reuse `SearchStatus.FOUND` (the facade only ever answers `found`; the handler
  shapes `invalid_pattern`/`invalid_scope`) and `UnreadablePackage(cpv, reason)`
  — its shape is exactly the installed/orphans unreadable entry (no repository).

The handler dispatches on `scope`. The vdb `aux_get` reader follows
`_build_aux_get`'s fault-tolerant pattern; `vardb.aux_get` on a missing CPV
raises a bare `KeyError` (`PortageKeyError` is a subclass of it), so the reader
catches `KeyError`/`CorruptionKeyError` to be safe.

### 7. The scans reuse the scan-runner; no warm-up

The installed/orphans scans run on `scan_runner.run_scan` exactly like the tree
scan — worker thread, progress forwarding, cooperative abort — so a client
disconnect releases `_PORTAGE_LOCK` the same way. The vdb is small and already on
local disk (~0.5 s for the full `DESCRIPTION` walk; ~1.2 s for the tree-CPV
enumeration the orphans scope needs), so `warmup.py` is unchanged and these
scopes need no pre-read.

## Risks / Trade-offs

- [Broad installed/orphans patterns match most of the vdb] → pagination with
  `total` (query-conventions); no silent cap; pages stable for an unchanged vdb.
- [Installed/orphans entries carry no repository, unlike tree entries] → honest:
  the source cannot be attributed from the vdb; the `scope` echo identifies the
  source, and the divergence is recorded here, in the spec, and on the docs page.
- [The orphans set is defined against the currently configured trees] → adding or
  dropping a repository changes which packages count as orphaned; this is the
  intended "configured tree" semantics, documented rather than hidden.
- [The SDK would shadow an enum-typed `scope` with a pydantic error] → avoided by
  typing `scope` as `str` and validating in the handler (decision 2); the
  `invalid_scope` status (with `valid_scopes`) stays reachable and testable.
- [vdb drift between pages shifts entries] → same no-snapshot guarantee as the
  tree scan (ADR 0008); documented, not hidden.
- [A future `"both"` scope would need a merged result shape] → deliberately
  deferred; the three scopes are distinct selections now.

## Migration Plan

Additive and backward compatible: a new optional `scope` parameter defaulting to
`"tree"`, a now-optional `pattern` (every existing call passes one, so none
breaks), new facade entry points and cores, and added response keys (`scope`
echo on every response, `valid_scopes` on `invalid_scope`). Existing clients
reading known keys are unaffected. The only behavioural change to existing calls
is that `pattern` is no longer required. Rollback is reverting the change.

## Open Questions

None — the three-way scope selection, the vdb-direct installed scan, the
version-level orphans cross-reference, the optional-pattern list-all, the
`{package, versions}` unit without repository, and the `str`-typed `scope` with
`valid_scopes` were all decided from evidence gathered on the target host and in
the installed SDK.