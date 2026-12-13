# Proposal

## Why

The server reports USE-flag metadata (`use-flags`, read-only) and manages the
keyword and mask configuration families, but it cannot manage USE-flag
configuration: an LLM client cannot enable or disable a flag for a package,
cannot remove a flag setting, and cannot set the host-global USE. The
`emerge` CLI has no command that edits `package.use` or the `USE` assignment in
`make.conf` — it is hand-written configuration data, so the gap cannot be
closed by delegating to a subprocess either. `package-keywords` and
`package-masking` established the write pattern (ADR 0009: direct atomic file
I/O over shared `config_files.py` machinery); USE flags are the natural next
write capability, and the first that touches `make.conf`. This change
introduces spec-level behavior (one new capability); it is not pure tooling.

## What Changes

- Add three MCP tools, each taking `flags` (a list of flag names) and an
  optional `packages` list of package atoms:
  - `flag_on(packages?, flags)` — explicitly enables a flag: guarantees the
    positive token, replacing a negated `-flag` occurrence when present;
  - `flag_off(packages?, flags)` — explicitly disables a flag: guarantees the
    `-flag` token, replacing a positive occurrence. The negated token is the
    only way to guarantee a flag is off: profile USE lives in repositories and
    is not editable, and a flag missing from `make.conf` is on whenever a
    profile or another layer enables it;
  - `flag_rm(packages?, flags)` — removes a flag in either form from the
    configuration; a record or line left without the flag returns it to the
    profile default. A flag the configuration does not mention is reported
    `not_found`, with a reason stating that its effective state is set by
    another layer (profile, `make.globals`, …).
- Two write targets selected by `packages`:
  - **omitted** → global mode: edit the `USE` assignment in
    `/etc/portage/make.conf` under one canonical form — **at most one `USE`
    assignment**. Multiple assignments (the reference host's manual-era
    `${USE}` accumulation idiom, which the maintainers deprecated) are
    consolidated into a single assignment on the first changing write: values
    concatenate in order, every literal token and external variable reference
    (`${CPU_FLAGS_X86}`) is kept verbatim, the first assignment's `${USE}` is
    kept and later redundant self-references dropped, comments survive, the
    conversion is crash-safe, and consolidation is refused when it would
    change what the file expands to (position-dependent references). New
    tokens are edited in place — the tool never creates a second assignment;
    only a `make.conf` with no `USE` assignment gets an appended
    `USE="${USE} ..."` line, which preserves the profile USE. Writes are
    atomic and preserve the rest of the file byte-for-byte; `source`
    statements, untokenizable values, consolidation-unsafe reference layouts,
    and a separate `/etc/make.conf` sibling refuse with
    `make_conf_ambiguous`, leaving the file untouched;
  - **present** → per-package mode: `/etc/portage/package.use/<category>`,
    one consolidated record per package.
- Inherit the family invariants for `package.use` from `package-keywords` /
  `package-masking`: `empty_parameter`, call-level `invalid_flag`, per-package
  `invalid_atom` with partial application, `category_wildcard_unsupported` for
  `cat/*` and `*/*` input, the `covered_by_wildcard` gate, one-record-per-package
  consolidation with `consolidated_from` provenance, crash-safe single-file →
  directory migration (`migration_blocked_by_wildcards`), orphan recovery.
- USE_EXPAND policy: value flags (e.g. `python_targets_python3_12`) are
  accepted in per-package mode only — Portage's `package.use` parser yields
  identical tokens for the bare flag form and its standalone colon-prefix
  token (`PYTHON_TARGETS:`), verified empirically (traps 36–38). In global
  mode they are refused (`use_expand_unsupported`): USE_EXPAND in `make.conf`
  lives in separate variables, outside this capability. USE_EXPAND variable
  names (e.g. `PYTHON_TARGETS`) are refused in both modes.
- Establish the `make.conf` write boundary: this is the first capability that
  writes `make.conf` (`package-keywords` and `package-masking` explicitly never
  do). A new ADR records the list of tools permitted to write `make.conf`
  (initially exactly `flag_on`, `flag_off`, `flag_rm` in global mode), a single
  writer module owns every `make.conf` edit, and a boundary-audit test keeps
  other modules out.
- Document, not enforce, the force/mask boundary: `use.force`, `use.mask`, and
  their `package.use` variants are applied last and unconditionally over
  everything this capability writes (verified in Portage source), so
  `flag_off` cannot defeat a forced flag and `flag_on` cannot defeat a masked
  one. The tools' descriptions and docs state the boundary; clients verify
  effective state with the existing `get_use_flag_info` (`forced`/`masked`).
- No listing tool (maintainer decision); the read-only `use-flags` capability
  and its requirements are unchanged — the write tools live in the new
  capability.

## Capabilities

### New Capabilities

- `package-use-flags`: management of the host's USE-flag configuration —
  enabling, disabling, and removing flags per package in
  `/etc/portage/package.use` and host-globally in the `USE` assignment of
  `/etc/portage/make.conf`, with the family write invariants, the USE_EXPAND
  policy, and the `make.conf` write boundary.

### Modified Capabilities

None. The `use-flags` capability stays read-only; its "flag tools never change
the system" requirement governs its own four metadata tools. No existing
requirement changes.

## Impact

- **Code**: new thin handler module `src/mcp_gentoo/package_use_flags.py`
  registered in `server.py` like the existing families; family adapter
  `src/mcp_gentoo/portage_use_flags.py` (token semantics, engine, statuses);
  `src/mcp_gentoo/portage_make_conf.py` as the single module that opens
  `make.conf` for writing; shared `config_files.py` machinery (scanner, input
  judge, migration, line plan/render, atomic write) reused, with the private
  plan/render pattern generalized for the `make.conf` writer as needed.
  `tests/unit/test_portage_boundary.py` sanctions the new adapter files; new
  unit tests (no Portage: `tmp_path`, injected fakes) and integration tests;
  `tests/prompts/` review task for the three new tools; README tool table and
  a new docs page; new ADR `docs/adr/0017-*.md` (make.conf write boundary).
- **Host state**: the first capability that writes `/etc/portage/make.conf`
  (the `USE` assignment only — never other variables, profiles, or
  `make.globals`) and the first that writes `/etc/portage/package.use`. The
  daemon runs as root, matching the package-sets precedent; no new credential,
  scope, or confirmation step.
- **Conventions touched**: Portage access (ADR 0003 typed-facade boundary —
  new adapters; USE_EXPAND classification reuses the read facade
  `portage_read`); the write boundary follows ADR 0009 (direct atomic file
  I/O for configuration data, never the emerge subprocess) — applied, plus the
  new ADR for the `make.conf` boundary and its tool list; logging unchanged
  (stderr-only, debug entries for the write operations like the families);
  docs and prompts per the project rules; packaging, deployment, and secrets
  unaffected.
- **Environment constraints verified during exploration by read-only
  inspection of the target host (Gentoo, Portage 3.0.83 — the development
  machine is that live system) and Portage source, not assumed**:
  - `make.conf` is parsed flat by the shlex-based `getconfig` (`KEY=VALUE`
    assignments with an optional `export`, emulated `source` statements) —
    shell control flow is unparseable by Portage itself, so the conservative
    line-level policy covers everything Portage accepts;
  - `make.conf` is parsed twice; the authoritative pass (feeding
    `configdict["conf"]`) happens after profile loading with an `expand_map`
    that holds profile values, so `${USE}` inside `make.conf` expands against
    the profile/accumulated USE (`varexpand` drops unknown variables to empty);
  - `USE` is one of Portage's `INCREMENTALS` — the resolver applies layers as
    sequential set operations (`flag` adds, `-flag` discards, `-*` resets),
    so a bare `USE="flags"` in `make.conf` is additive to the profile USE;
    the source-reading "replaces" assumption was disproved by the QEMU-guest
    spike (a bare append kept all 222 profile flags — trap 39);
  - the reference host's `make.conf` is flat with twenty-eight `USE`
    assignments — one plain `USE="rsync-verify ${CPU_FLAGS_X86}"` followed by
    twenty-seven `USE="${USE} ..."` accumulation lines — with section
    comments between them, no `source` statements, no separate
    `/etc/make.conf`, and the only non-self reference (`${CPU_FLAGS_X86}`,
    line 15) assigned before the first `USE` line 18; the maintainers
    declared the accumulation idiom a manual-management artifact obsoleted by
    automated management, so the tools consolidate it to the canonical
    single-assignment form on the first changing write;
  - force/mask are applied last and unconditionally over the merged USE
    (`myflags.update(self.useforce)` then `myflags.difference_update(
    self.usemask)`) — the documented, non-enforced boundary above;
  - `package.use` loads through `UseManager._parse_user_files_to_extatomdict`
    → `grabdict_package(recursive=1, allow_wildcard=True, allow_repo=True,
    verify_eapi=False, allow_build_id=True, allow_use=False)`: USE-bracket
    atoms (`cat/pkg[ssl]`) are not accepted, and the loader takes exact
    versions only — version globs are dropped (trap 36); the USE_EXPAND
    colon prefix is a standalone `VAR:` token and the bare flag form parses
    to identical tokens (trap 37);
  - per-package `package.use` tokens are appended to the base USE per package
    (`configdict["pkg"]["USE"]`, "this gets appended to USE") with record
    ordering through `ordered_by_atom_specificity`;
  - the reference host's `package.use` is a directory with 50 files —
    per-category names plus arbitrary names (`_llvm_slots`) — carrying
    `atom token -token` records and one real wildcard record
    (`dev-qt/* widgets`), which is gate-fixture material;
  - pinned during implementation by the two spikes: the exact atom grammar
    the `package.use` loader accepts and the USE_EXPAND classification
    behavior (host-side read-only spike — traps 36–38); the zero-assignment
    `USE="${USE} ..."` append, the consolidation equivalence, and the
    position-dependent-reference refusal counterexample against real
    settings snapshots (QEMU-guest spike — trap 39). The integration suite
    (task 2.4) re-proves the equivalences as regressions. Every write probe
    and the whole integration suite run in the QEMU VM (ADR 0014 — the
    single integration tier, disposable overlay); the host — a live Gentoo
    system — runs the unit suite (`make check`) and read-only probes only.
- **No breaking changes**: the read-only tools are untouched; every surface is
  additive; no dependency, packaging, or deployment changes.