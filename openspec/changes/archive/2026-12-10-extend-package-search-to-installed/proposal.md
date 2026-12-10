# Proposal

## Why

`search_packages` answers "which packages in the **tree** match this string?" —
but the tree is not the system. A package that is installed and then leaves every
configured repository (removed from an overlay, a slot the tree no longer carries,
a package merged from a now-unconfigured ebuild source) is invisible to the only
search the server offers. Verified on this host (Portage 3.0.83): **85 installed
versions (CPVs) are absent from every configured tree**, spread over **67
packages** — one of which (`dev-python/backports-tarfile`) is a whole-package
orphan. The installed database (`var/db/pkg`) is the authoritative record of what
the system actually carries, so a client asking "what do I have installed that
matches *X*?" or "which installed packages are no longer in any tree?" cannot be
answered today. Search should be able to read the installed database.

## What Changes

This change introduces spec-level behavior: it **modifies** the existing
`package-search` capability (not a tooling-only change; `skip_specs` is not set).

- Add an optional `scope` parameter to the existing `search_packages` tool:
  `tree` (default — current behavior, unchanged), `installed`, or `orphans`. The
  default keeps every existing call behaving exactly as today, so this is **not**
  a breaking change. A `scope` value outside the three is reported as
  `invalid_scope` with a reason and a `valid_scopes` list — never silently
  corrected.
- The `installed` scope scans the **installed database** (`vardb`, `vartree`)
  instead of the repository tree: it enumerates installed CPVs, matches the
  pattern against each package's atom and its installed versions' `DESCRIPTION`,
  and reports one entry per matching installed package. Orphan packages (present
  in no tree) are reported — that is the gap this change closes.
- The `orphans` scope restricts the installed database to **orphan versions**: it
  reports an installed package only when it has at least one installed version
  absent from every configured tree, and the reported `versions` are exactly those
  orphan versions. This covers both whole-package orphans (every version orphan)
  and packages with individual orphan versions.
- `pattern` becomes **optional**: when omitted, the tool lists every package in
  the selected scope (paginated) without matching; when present, it keeps its
  matching meaning within the scope.
- The `installed` and `orphans` result unit is the **package with its versions**
  (`{package, versions}`), not the `(repository, package)` pair: `vardb` exposes
  no repository attribution, so an installed entry cannot honestly name a
  repository. The tree scope keeps its `(repository, package)` unit and its "no
  version" contract unchanged.
- Pattern grammar, pagination, deterministic ordering, explicit `unreadable`
  reporting, "empty is never an error", and read-only behavior all carry over from
  the existing `package-search` and `query-conventions` requirements to the new
  scopes.
- New typed facade functions in `src/mcp_gentoo/portage_read.py` implement the
  installed and orphans scans; the existing scan core and handler pattern are
  reused. `docs/package-search.md` documents the new scopes and the optional
  pattern.

Environment constraints verified against this host during exploration (Portage
3.0.83, not assumed):

- The installed database carries **2,172 CPVs** across **2,065 packages**;
  `vardb.cpv_all()`, `vardb.cp_all()`, `vardb.cp_list(cp)`, and
  `vardb.aux_get(cpv, keys)` all work and are the native enumeration/read
  surface.
- **85 installed CPVs are absent from every configured tree** (the orphans),
  spread over **67 packages**: **1** of those packages is a whole-package orphan
  (present in no tree) and **66** are present in a tree but carry one or more
  orphan versions — confirmed by differencing `vardb.cpv_all()` against the union
  of every repository's `cp_list`. This is why `orphans` uses version-level
  granularity: a package-level-only definition would report just the 1.
- Reading `DESCRIPTION` for every installed CPV takes **~0.5 s** (vs ~157 s cold
  for the tree scan): the installed database is small and already on local disk,
  so the installed/orphans scopes need no warm-up and are far cheaper than the
  tree scan.
- `vardb`/`vartree` expose **no repository-attribution API** (no repo surface on
  `vartree`), so an installed entry cannot be tied to a repository; this is why
  the installed/orphans result unit drops `repository`.
- `vardb.aux_get` on a missing CPV raises a bare `KeyError` (`PortageKeyError` is
  a subclass of it, so the existing fault-tolerant wrapper's `except` still
  catches it); the scan enumerates from `cpv_all()`, so this path is defensive.

Affected conventions: **Portage access** — the new scans live in the typed facade
under `portage_read.py` per ADR 0003 (lazy `portage` imports, work serialized on
`_PORTAGE_LOCK`, plain dataclasses across the boundary); **logging** — stderr-only,
debug-level call logging consistent with the other tools (ADR 0002). No packaging,
deployment, secrets, or dependency impact.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `package-search`: the tool gains a `scope` parameter selecting the tree, the
  installed database, or orphans, and an **optional** `pattern`. New requirements
  cover the scope parameter and its validation (`invalid_scope` with a
  `valid_scopes` list), the omitted-pattern listing behavior, the installed-scope
  matching and result shape (`{package, versions}`), and the orphans-scope
  semantics (installed versions absent from every tree). The existing requirement
  "Search matches names or version descriptions" is **modified** to make the
  pattern optional; the existing tree-scope requirements continue to govern
  `scope="tree"` (the default) unchanged.

## Impact

- `src/mcp_gentoo/portage_read.py`: new installed- and orphans-scan entry points
  plus their scan cores (injected handles, no Portage import in the core,
  unit-testable with fakes per the existing split); reuse of `_build_vardb`,
  `_build_portdb`, and the fault-tolerant `aux_get` wrapper.
- `src/mcp_gentoo/package_search.py`: the handler gains the `scope` parameter
  (validated, with `invalid_scope` + `valid_scopes`), the optional `pattern`, and
  the installed/orphans response shaping; the scan runs on the shared
  `scan_runner.run_scan` worker-thread pattern.
- `docs/package-search.md`: document the `scope` parameter, the optional
  `pattern`, the installed/orphans result units, and the orphan case; no mkdocs
  nav change (page already exists).
- `tests/unit`: fake-Portage coverage of the installed/orphans scan cores, scope
  validation, the optional pattern, and response shaping; `tests/integration`:
  real-Portage coverage of the new scopes.
- No changes to existing tools' contracts, configuration, deployment artifacts,
  or dependencies. Rollback is reverting the change.