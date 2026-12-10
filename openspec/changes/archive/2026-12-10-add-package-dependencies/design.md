# Design

## Context

See `proposal.md` — Why. This change adds the first dependency reads on top of
the existing typed Portage adapter (`src/mcp_gentoo/portage_read.py`, ADR 0003)
and the read-only guarantee (ADR 0007). The `package-inspection` capability
already established the patterns this change follows: a typed adapter returning
plain dataclasses, lazy `portage` imports so the unit suite stays independent of
Gentoo, one settings snapshot per call, and version ordering via `cpv_sort_key`.

API facts verified against **Portage 3.0.83** on the target host by running them,
not read from documentation (published examples mostly predate Portage 3.x):

- `portdb.aux_get(cpv, ("BDEPEND","DEPEND","RDEPEND","PDEPEND","IDEPEND"))`
  returns raw dependency strings. They carry operators (`>=`), slots (`:0=`),
  USE conditionals (`curl? ( ... )`), blockers (`!pkg`, `!!pkg`), and OR groups
  (`|| ( a b )`).
- `portage.dep.use_reduce(raw, uselist=..., eapi=..., flat=False)` evaluates USE
  conditionals and returns OR groups as nested lists. With `flat=True` the
  OR-group extents are ambiguous (a standalone atom between two groups cannot be
  told apart from a group member); `flat=False` is unambiguous.
- `getmaskingstatus(cpv, settings, portdb)` returns `[]` for an unmasked version.
  Iterating `cp_list` newest-first (via `cpv_sort_key`) and taking the first
  empty-status version yields the current version. Verified on
  `dev-build/cmake`: masked `9999`, `4.4.5`, `4.3.6` are skipped and `4.3.5`
  (stable, unmasked) is chosen. `portdb.xmatch("bestmatch-visible", atom)`
  agrees with this selection.
- `portage.dep` is part of the Portage 3.x surface (foundation design decision
  14) but is not yet used by the adapter.

## Goals / Non-Goals

**Goals:**

- Report declared dependencies per type through the existing typed-adapter
  boundary, so no untyped Portage object crosses into the codebase.
- Resolve which version to report: the named version, or the current unmasked
  version for the host architecture.
- Shape the result so an LLM client can answer "what does this package depend
  on?" and can understand and relay a failure.
- Keep unit tests independent of Gentoo and Portage; cover real Portage in
  `tests/integration`.

**Non-Goals:**

- Dependency resolution — mapping declared atoms to the concrete versions a
  resolver would install. Explicitly out of scope, consistent with
  `add-package-info`'s non-goals and foundation decision 13 (the resolver
  orchestration lives in private `_emerge`, outside the supported API).
- Reverse dependencies, USE-dependency explanation, or "why is this masked"
  beyond the failure `reason`.
- Any operation that changes the system.
- Caching.

## Decisions

### 1. Return declared atoms via `use_reduce`, not resolved versions

The tool reports dependency atoms as the ebuild declares them — operators and
slots preserved — evaluated against the host's effective USE. It does **not**
resolve an atom to the concrete version that would be installed.

Evidence: `use_reduce` is Portage's public evaluator for USE conditionals and
yields exactly "what this package declares it needs on this host." Resolving to
concrete versions would require the resolver orchestration that foundation
decision 13 places outside the public API, and `add-package-info` already listed
"dependency resolution" as a non-goal.

*Alternatives considered:* **resolve per atom with
`xmatch("bestmatch-visible")`** — rejected; it turns a read into a partial
resolver, cannot reduce an OR group to a single choice, and crosses the boundary
the project deliberately drew. **return the raw `aux_get` string** — rejected; it
is not a list of packages and pushes parsing onto the client.

### 2. Five tools over one parameterized tool

Each dependency type gets its own tool — `get_build_dependencies` (BDEPEND),
`get_target_build_dependencies` (DEPEND), `get_runtime_dependencies` (RDEPEND),
`get_post_dependencies` (PDEPEND), `get_install_phase_dependencies` (IDEPEND) —
all delegating to one adapter core
`portage_read.get_dependencies(atom, version, dep_type)`.

Evidence: a tool's docstring is its client-facing description, so per-type names
are self-documenting; the shared core keeps the logic in one place. This matches
the request for a separate request per type.

*Alternatives considered:* **one tool with a `dep_type` parameter** — rejected as
less explicit for clients and against the stated "separate request per type."

### 3. Version resolution: named version, else newest unmasked by descent

When `version` is named, use it and validate existence (`version_not_found`
otherwise). When omitted, iterate `cp_list` newest-first (`cpv_sort_key`) and
report the first version whose `getmaskingstatus` is empty. If none is unmasked,
report a detailed failure status rather than guessing.

Evidence: this matches "what would be current/installable on this host," and was
verified on `dev-build/cmake` (→ `4.3.5`, not the masked `9999`).

*Alternatives considered:* **newest in tree regardless of masking** — rejected;
it returns the live `9999` ebuild, which is not the current version. **require a
version** — rejected; the caller may not know it.

### 4. Structured representation for OR groups and blockers

Each dependency entry is a structured object: `{"atom": ...}` for a single atom,
`{"or": [...]}` for an OR group, `{"blocker": ...}` for a blocker. These are
built from `use_reduce(..., flat=False)`, collapsing the `||` markers into `or`
objects and keeping the atom as declared (operator, slot, package-side USE deps
such as `[ssl]`).

Evidence: `flat=False` keeps OR-group boundaries unambiguous. A structured shape
avoids the misleading "all alternatives are required" reading of a flattened OR
group and gives the LLM client an explicit, testable form.

*Alternatives considered:* **nested bare lists** — workable but mixes types in
one array and is less explicit; **flatten and drop the OR marker** — rejected as
misleading.

### 5. Failure reporting: concrete status plus an LLM-readable reason

Failures carry a machine-readable `status` (`package_not_found`,
`no_version_for_architecture`, `all_versions_masked`, `version_not_found`) plus
a `reason` string written to be understood and relayed by an LLM. The reason is
phrased from `getmaskingstatus`'s reasons (`~amd64 keyword`, `package.mask`,
`missing keyword`), not dumped as raw Portage strings.

Evidence: the consumer is primarily an LLM, which should be able to explain the
outcome and suggest a next step; the status remains the stable machine contract.

*Alternatives considered:* **code only** — rejected; it loses the "why." **raw
Portage reason list as the primary form** — rejected; those are internal strings
we do not guarantee, though they inform the reason text.

### 6. One settings snapshot and tree handle per call, as in `inspect_package`

Build one `portage.config`, one `portdbapi`, and read `settings["USE"]` once per
call, passing them through; keep `portage` imports lazy inside the builder
functions.

Evidence: mirrors `inspect_package` (decision 7 of `add-package-info`); keeps the
snapshot consistent across a result and the unit suite importable without Gentoo.

### Note on ADRs

No new ADR is required. The Portage-access and read-only boundaries are governed
by the existing ADR 0003 (typed facade) and ADR 0007 (read-only); the decisions
above are feature-level and are recorded here with their evidence.

## Risks / Trade-offs

- **[Risk] `use_reduce` / `Atom` are internal Portage surface that can move
  between releases.** → *Mitigation:* confined to `portage_read.py`; integration
  tests exercise real Portage; any new trap is recorded in
  `docs/portage-api-traps.md`.
- **[Risk] OR-group ambiguity if `flat=True` is used by mistake.** → *Mitigation:*
  use `flat=False` and collapse markers; cover the representation with a unit
  test.
- **[Risk] "Current version" depends on the host's keyword/USE configuration**, so
  the same package can resolve differently on two hosts. → *Mitigation:* accepted;
  it reflects the server host, which is what a caller wants. Integration tests
  assert against the curated package list, not absolute versions.
- **[Trade-off] One adapter call per field/version means more Portage calls.**
  Accepted for testability and failure isolation, consistent with
  `add-package-info`; revisited only if a profile shows it matters.
- **[Trade-off] Failure `reason` text is phrased by us, not a guaranteed Portage
  string.** Accepted; the `status` is the machine-readable contract, the `reason`
  is explanatory.

## Migration Plan

Nothing is deployed, so rollback is deleting files. Order of work: extend the
typed adapter with the dependency core, add the tool module, register the tools
on the gated server, add `docs/package-dependencies.md` (and any new trap notes),
then verify against a real package that every version resolves, every field is
populated, and nothing changes on the host.

## Open Questions

None outstanding. The version-selection and failure-reporting questions raised
during exploration were resolved during this design (named-version-or-newest-
unmasked; concrete status plus an LLM-readable reason).