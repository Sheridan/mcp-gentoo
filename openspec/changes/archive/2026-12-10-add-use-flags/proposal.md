# Proposal

## Why

The server answers package-centric questions (`inspect_package`,
`get_*_dependencies`), but USE-flag troubleshooting needs flag-centric ones:
what does this flag mean, which packages declare or require it, which flags
exist on this host at all. LLM clients debugging a Gentoo system cannot get
those answers today. Exploration verified that Portage 3.x provides no
ready-made answer for any of them — it keeps no reverse IUSE index and does
not load USE descriptions at all — so the capability needs real scan machinery
with honest failure, completeness, and pagination semantics. This change
introduces spec-level behavior (two new capabilities); `skip_specs` is false.

## What Changes

- **New capability `use-flags`** — four read-only tools:
  - `get_use_flag_info` — flag metadata in a three-tier description model
    (global, per-repository, per-package) plus host state (enabled, forced,
    masked) and USE_EXPAND membership; honest `found` /
    `used_but_not_found` / `flag_not_found` / `invalid_flag` statuses.
  - `find_packages_using_use_flag` — packages that declare the flag in IUSE
    or reference it in dependencies (`flag?` conditionals and `pkg[flag]`
    USE-deps, modifiers included, all five dep types); per-package version
    granularity (all versions vs explicit list); winning-repository name;
    an explicit `unreadable` section for broken ebuilds.
  - `list_use_flags` — the union of documented and tree flags, names only,
    regex-filtered.
  - `list_use_expand_flags` — USE_EXPAND variables with their documented
    values, descriptions, and host-enabled state.
- **New capability `query-conventions`** — the shared request/response
  conventions every tool follows: the accepted PMS atom subset (validated by
  Portage), case-sensitive `search`-semantics regex rules, USE-flag-name
  grammar, offset/limit pagination (default limit 512, `total`, deterministic
  order), progress notifications for long-running calls, and the principle
  that tool output hides nothing.
- **Adapter and server machinery**: a fault-tolerant full-tree scan core in
  the typed Portage facade (module placement decided in design), description
  source parsing, a startup warm-up thread (plain file I/O, no Portage lock,
  stderr logging), progress-notification support (SDK 2.x support verified
  as a design spike), and request-cancellation handling.
- **Docs**: `docs/use-flags.md` plus mkdocs nav, new entries in
  `docs/portage-api-traps.md`, and an ADR for the load-bearing scan-strategy
  decision (per-call scan + warm-up + per-page re-scan pagination).
- **Not breaking**: existing tools keep their current contracts
  (`category/package` parameter); their `PortageKeyError` vulnerability is
  handled in a separate follow-up change.

## Capabilities

### New Capabilities

- `use-flags`: USE-flag information for a Gentoo host — flag metadata across
  all description tiers, packages declaring or referencing a flag, the
  available-flag set, and USE_EXPAND variables and values. Read only; never
  changes the system.
- `query-conventions`: shared conventions for tool parameters and responses —
  atom, regex, and flag-name grammars with their invalid-input statuses,
  pagination of unbounded lists, progress notifications for long-running
  calls, and the nothing-hidden output principle.

### Modified Capabilities

None. `package-inspection`, `package-dependencies`, and `authorization` keep
their requirements; extending existing tools to the general atom grammar and
adding a broken-ebuild status to them are separate future changes.

## Impact

- **Code**: new handler module and adapter module(s) under `src/mcp_gentoo/`
  (typed Portage facade per ADR 0003 — whether the scan core extends
  `portage_read.py` or joins it as a sibling facade module, and the matching
  `test_portage_boundary.py` update, is a design decision); tool registration
  in `server.py`; startup warm-up; cancellation handling.
- **Conventions touched**: Portage access (ADR 0003 — all Portage entry
  points stay behind the typed facade), logging (ADR 0002 — warm-up and scan
  logging to stderr), docs (new page, traps, ADR). Packaging, deployment, and
  secrets are untouched.
- **Environment constraints verified against the target host** (Portage
  3.0.83, not assumed):
  - No reverse IUSE index exists (`IndexedPortdb` indexes descriptions for
    `emerge --search` only). A full-tree scan covers 39,613 CPVs / 26,078 CPs
    and measures ~157 s cold / ~8 s warm on the network-backed tree; each
    page of a paginated result is a full re-scan.
  - Eight tree packages raise `PortageKeyError` from `aux_get` because their
    md5-cache entry is invalid and sourcing the ebuild fails in an eclass;
    the fallback re-runs per fresh `portdbapi` instance (`_broken_ebuilds` is
    per-instance), so scans must be fault-tolerant and report unreadable
    packages instead of failing.
  - Portage itself never loads USE descriptions. `profiles/use.desc` exists
    in only 3 of 14 configured repositories; `profiles/desc/*.desc` in 3
    repositories (52 files in the main one). `use.local.desc` is a deprecated
    (GLEP 56) egencache-generated mirror of `metadata.xml` and is not used as
    a source.
  - `metadata.xml` coverage is ~100% of CPs; per-package flag descriptions
    are rare (at most ~36 packages carry one for a common flag), so the
    package tier returns in full without pagination.
  - md5-cache: 33,820 entries in the main repository, refreshed with repo
    syncs; most overlays carry none — their ebuilds always take the
    metadata-phase fallback path.
  - 211 CPVs are duplicated across repositories (overlay overrides); results
    report one entry per package with the winning repository's data and name.
  - `xmatch`/`Atom` accept `cat/pkg`, `=CPV` with version globs, operators
    (`>=`, `<=`, `~`), slots, and USE-deps; they reject name globs (`cat/*`)
    and bare category names — the atom grammar for `query-conventions`.
  - Documented flags total 1,967 versus 6,807 flags in tree IUSE; 4,908 tree
    flags are documented nowhere and 68 documented flags are absent from the
    tree — `list_use_flags` must return the union.
  - Portage exports no API to enumerate USE conditionals (`use_reduce`
    evaluates them against host USE; `get_required_use_flags` is for
    REQUIRED_USE), so reference detection is a token scan of raw dep strings
    with grammar edges settled as a design spike.
- **Tests**: unit tests run on fakes (broken ebuilds cannot be fixtures);
  integration tests make a small number of full-scan calls against the real
  tree at measured warm cost, following `docs/test-packages.md`.
