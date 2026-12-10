# Proposal

## Why

The server can inspect a named package, resolve its dependencies, and scan
USE-flag usage, but it cannot answer the most basic discovery question:
"which packages match this string?" An LLM client that does not already know
a package name has no way to find one — the tree carries ~19,500 packages in
the main repository alone (verified on this host), so guessing names does not
scale. Package search is the missing entry point of the read-only toolset.

## What Changes

This change introduces spec-level behavior: a new capability, `package-search`
(not a tooling-only change).

- New MCP tool `search_packages(pattern, offset, limit)`: the pattern is a
  case-sensitive regular expression with search semantics (query-conventions)
  matched against the package atom `category/package` and against the
  `DESCRIPTION` of the package's versions. A package entry carries no version.
- The result unit is the `(repository, package)` pair: a package present in
  several configured repositories yields one entry per repository that
  provides a matching copy. This deliberately diverges from the USE-flag
  scan's "reported once, with the winning repository" contract — the
  divergence and its rationale are recorded in `design.md`.
- A new typed facade function in `src/mcp_gentoo/portage_read.py` implementing
  the per-repository tree scan; a new tool module
  `src/mcp_gentoo/package_search.py`; registration in `server.py`.
- New documentation page `docs/package-search.md`, added to the mkdocs nav.
- No existing tool, spec requirement, or contract changes.

Environment constraints verified against this host during exploration (not
assumed):

- 14 configured repositories; the gentoo repository carries 19,476 CPs;
  211 CPVs are duplicated across repositories (trap 10 in
  `docs/portage-api-traps.md`).
- Per-repository reads are native Portage 3.x API, verified live:
  `cp_all(trees=[repo])` lists a repository's CPs (missing categories are
  survived silently by `portage.util.listdir`), `cp_list(cp, mytree=repo)`
  lists that repository's versions (each a `_pkg_str` carrying `.repo`), and
  `aux_get(cpv, keys, mytree=repo)` reads the metadata from that repository's
  own md5-cache, falling back to the metadata phase, raising `PortageKeyError`
  for a broken ebuild.
- The existing `_scan_tree` deduplicates CPVs (trap 10's resolution); the
  search scan deliberately does not deduplicate — duplicates are the point.
- The startup warm-up pre-reads md5-cache entries, which is exactly what
  `aux_get(mytree=...)` reads, so the search scan inherits the warm-path
  behavior (ADR 0008).

Affected conventions: **Portage access** — the new scan lives in the typed
facade under `portage_read.py` per ADR 0003 (lazy `portage` imports, work
serialized on `_PORTAGE_LOCK`); **logging** — stderr-only, debug-level call
logging consistent with the other tools (ADR 0002). No packaging, deployment,
or secrets impact; no new dependencies.

## Capabilities

### New Capabilities

- `package-search`: finding the packages whose name or version description
  matches a search string — per-repository result entries, the
  query-conventions pattern grammar and pagination, explicit unreadable
  reporting, and read-only behavior over the tree.

### Modified Capabilities

None. The `use-flags` requirement "The reporting repository is named per
package" (a package present in several repositories is reported once, with
the winning repository) continues to govern the USE-flag tools; `search_packages`
carries its own per-repository contract in the new capability. The divergence
is a deliberate design decision, recorded in `design.md` of this change.

## Impact

- `src/mcp_gentoo/portage_read.py`: new search entry point plus its
  per-repository scan core (injected handles, no Portage import in the core,
  unit-testable with fakes per the existing pattern).
- `src/mcp_gentoo/package_search.py`: new tool module — async handler with
  progress reporting and cooperative abort (the `use_flags.py` scan pattern),
  pattern compilation, pagination, response shaping.
- `src/mcp_gentoo/server.py`: register the new tool.
- `docs/package-search.md` + `mkdocs.yml` nav entry.
- `tests/unit`: fake-Portage coverage of the scan core and handler;
  `tests/integration`: real-Portage coverage.
- No changes to existing tools, configuration, deployment artifacts, or
  dependencies.