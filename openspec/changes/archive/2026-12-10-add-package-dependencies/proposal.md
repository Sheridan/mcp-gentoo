# Proposal

## Why

When a package misbehaves, the administrator (or the LLM helping them) needs to
know what that package depends on. The existing `package-inspection` tool reports
version metadata — description, `KEYWORDS`, `IUSE`, installed/masked — but nothing
about dependencies. Gentoo packages declare dependencies across five distinct
variables (`BDEPEND`, `DEPEND`, `RDEPEND`, `PDEPEND`, `IDEPEND`), each with
different semantics, and a raw dependency string is not a list of packages. This
change adds read-only tools that answer "what does `dev-build/cmake` depend on?"
per dependency type.

This change introduces **spec-level behavior** (a new capability); it is not pure
tooling, so `skip_specs` is not set.

## What Changes

- Add **five** new MCP tools, one per dependency type, sharing one adapter core:
  - `get_build_dependencies` — `BDEPEND` (build-host / CBUILD tools)
  - `get_target_build_dependencies` — `DEPEND` (target / CHOST build dependencies)
  - `get_runtime_dependencies` — `RDEPEND` (runtime)
  - `get_post_dependencies` — `PDEPEND` (runtime not required immediately; cycle-breaking)
  - `get_install_phase_dependencies` — `IDEPEND` (`pkg_*` phase dependencies)
- Each tool takes a `package` atom (`category/package`, required) and an optional
  `version`.
- Return the **declared** dependency atoms — not resolved to concrete versions.
  USE conditionals are evaluated against the server host's effective USE; the
  result is "what this package declares it needs on this host".
- Represent OR groups and blockers as structured objects, not bare strings.
- Version resolution: use the named version, or when omitted, descend from the
  highest version toward stable and return the first version unmasked for the
  host architecture (live `9999` ebuilds only when explicitly unmasked).
- Report failures with a concrete status plus a human/LLM-readable `reason`
  (`package_not_found`, `no_version_for_architecture`, `all_versions_masked`,
  `version_not_found`).
- Read only: nothing is installed, removed, merged, unmerged, or synced.

Environment constraints verified against the target host (Portage 3.0.83), not
assumed:

- `portdb.aux_get(cpv, ("BDEPEND", "DEPEND", "RDEPEND", "PDEPEND", "IDEPEND"))`
  returns raw dependency strings carrying operators (`>=`), slots (`:0=`),
  USE conditionals (`curl? ( ... )`), blockers (`!pkg`), and OR groups (`|| ( )`).
- `portage.dep.use_reduce(raw, uselist=..., eapi=..., flat=False)` evaluates USE
  conditionals and preserves OR-group structure as nested lists.
- `getmaskingstatus(cpv, settings, portdb)` returns `[]` for an unmasked version;
  iterating versions newest-first and taking the first unmasked one yields the
  current version (verified: `dev-build/cmake` → `4.3.5`, not the masked `9999`).

Affected conventions:

- **Portage access** — new reads go through the typed facade `portage_read`
  (ADR 0003); `portage.dep` is imported lazily inside the adapter, keeping the
  unit suite independent of Gentoo.
- **Read-only** — extends the read guarantee of ADR 0007; no write path is added.
- **Logging** — stderr only (ADR 0002); no new logging configuration.
- **Packaging / deployment / secrets** — not touched.

## Capabilities

### New Capabilities

- `package-dependencies`: read-only reporting of a package's declared
  dependencies, one tool per dependency type (`BDEPEND`, `DEPEND`, `RDEPEND`,
  `PDEPEND`, `IDEPEND`). Owns version resolution (named version or current
  unmasked version), USE evaluation against the host, the structured
  atom/OR/blocker representation, and the detailed failure status. It is a
  separate capability from `package-inspection` because it exposes different
  tools with a different response shape.

### Modified Capabilities

None. `package-inspection` requirements are unchanged; this adds a distinct
capability rather than extending an existing one.

## Impact

- `src/mcp_gentoo/portage_read.py` — new `get_dependencies` core, a `DepType`
  enum, and result dataclasses; uses `portage.dep.use_reduce` and the existing
  `getmaskingstatus` wiring.
- `src/mcp_gentoo/package_dependencies.py` (new) — five tool handlers plus
  `register(server)`, mirroring `package_info.py`.
- `src/mcp_gentoo/server.py` — register the five tools on the gated server.
- `docs/package-dependencies.md` (new); possible additions to
  `docs/portage-api-traps.md` if `use_reduce`/`Atom` surface new traps.
- Tests — unit tests with fakes (no Gentoo/Portage) and integration coverage
  against real Portage.
- No changes to dependencies, deployment artifacts, or secrets.