# Proposal

## Why

The server reports the tree's `KEYWORDS` per version, but it knows nothing
about the user's keyword (stability) configuration: an LLM client cannot
accept `~amd64`/`amd64`/`**` for a package, cannot withdraw an acceptance, and
cannot see what is configured in `/etc/portage/package.accept_keywords`. The
`emerge` CLI has no command that edits this configuration — it is hand-written
file data, so the gap cannot be closed by delegating to a subprocess either.
The authorization spec already anticipates writes ("one credential is
sufficient for read operations and for write operations alike") and
package-sets established the write pattern (ADR 0009), so keyword-configuration
management is the natural next write capability. This change introduces
spec-level behavior (a new capability plus a modification to
package-inspection); it is not pure tooling.

## What Changes

- Add three MCP tools:
  - `add_keywords(packages, keywords)` — accepts keyword tokens (`amd64`,
    `~amd64`, `**`, …) for a batch of package atoms, writing them into
    `/etc/portage/package.accept_keywords/<category>`;
  - `remove_keywords(packages, keywords)` — removes exactly the named tokens
    from the package's configuration lines, preserving the rest; an entry left
    without tokens is removed, returning the package to its tree-defined
    keywords;
  - `list_configured_keywords(atom)` — read-only overview of what is
    configured, with an optional atom filter that accepts the wildcard forms
    (`cat/*`, `*/*`); reads `/etc/portage/package.accept_keywords` in both its
    single-file and directory forms and never mutates.
- Enforce a write invariant: **one configuration record per package**, in the
  canonical file `/etc/portage/package.accept_keywords/<category>`. Both write
  tools consolidate scattered or duplicate records of the targeted atoms
  automatically — exact-atom matching only; wildcard records are never merged,
  moved, or rewritten.
- Refuse wildcards as tool input: `cat/*` or `*/*` in `packages` reports
  `category_wildcard_unsupported` per package with per-package guidance. When
  a covering wildcard record grants an overlapping keyword, the operation is
  gated with a `covered_by_wildcard` rejection — symmetric for add and remove
  — instructing the client to resolve the wildcard first and consult the
  operator.
- Migrate the single-file form on any write operation: `/etc/portage/
package.accept_keywords` as a file is converted into a directory with the lines
split into per-category files, crash-safe (the original is kept as a backup
until the split content is verified, then removed); orphaned comments and
unparseable lines land in `_unclassified_`; wildcard lines in the file block
the migration (`migration_blocked_by_wildcards`, nothing is mutated).
- Drain the legacy `/etc/portage/package.keywords`: records of targeted atoms
  move into the canonical files during consolidation; the legacy file itself is
  never deleted or restructured, and untouched atoms are left alone.
- Validate and report in statuses written as English instructions for LLM
  readers: keyword tokens are validated call-level against the keyword grammar
  (`**` or `[~]architecture`) → `invalid_keyword`; package atoms are validated
  per package under the query-conventions grammar → `invalid_atom` with partial
  application like `add_to_set`; per-package results carry
  `added`/`already_present`/`removed`/`not_found`/`consolidated_from` with the
  file and line detail of existing records.
- Extend `inspect_package` (package-inspection): every version entry gains
  `configured_keywords` (tokens of the configuration entries that match that
  version) and `effective_keywords` (the resulting tokens by which that version
  is accepted on this host — the tree `KEYWORDS` resolved against
  `ACCEPT_KEYWORDS` ∪ configured keywords). The existing `architectures` and
  `masked` fields are unchanged; no new masking behavior is introduced.
- Never touch profiles or `make.conf`: every write lands in
  `package.accept_keywords` (plus the legacy drain); global acceptance stays
  the administrator's job.

## Capabilities

### New Capabilities

- `package-keywords`: management of the per-package keyword (stability)
  configuration in `/etc/portage/package.accept_keywords` — adding and
  removing keyword tokens with partial application and instruction statuses,
  one-record-per-package consolidation, single-file-to-directory migration,
  legacy `package.keywords` drain, and a read-only listing of the configured
  records.

### Modified Capabilities

- `package-inspection`: the `inspect_package` version entries gain two new
  fields — `configured_keywords` and `effective_keywords` — beside the tree's
  `architectures`. Additive response fields; every existing requirement is
  unchanged.

## Impact

- **Code**: new handler module `src/mcp_gentoo/package_keywords.py` registered
  in `server.py` like the existing capabilities; per-version fields added in
  `portage_read.py`/`package_info.py`; `tests/unit/test_portage_boundary.py`
  grows a sanctioned adapter file if the implementation reuses Portage's
  configuration machinery (expected — see constraints below); a
  `tests/prompts/` review task covers the three new tools and the altered
  `inspect_package` contract.
- **Host state**: the first capability that writes
  `/etc/portage/package.accept_keywords` and drains targeted records from the
  legacy `/etc/portage/package.keywords`. The daemon runs as root, matching the
  package-sets precedent; no new credential, scope, or confirmation step is
  introduced.
- **Conventions touched**: Portage access (ADR 0003 typed-facade boundary —
  the adapter audit test); the write boundary follows the ADR 0009 precedent
  (direct atomic file I/O for configuration data, never the emerge subprocess)
  — no new ADR is needed, the change applies the existing decision; logging
  unchanged (stderr-only, debug entries for the write operations); docs gain a
  page and an api-reference entry; packaging, deployment, and secrets
  unaffected.
- **Environment constraints verified on the target host (Gentoo, Portage
  3.0.83)**:
  - `/etc/portage/package.accept_keywords` exists as a directory with
    per-category files (56 files; some carry arbitrary non-category names such
    as `numpy` — filenames are convention, not a Portage requirement, and the
    loader reads the directory recursively);
  - `KeywordsManager`
    (`portage/package/ebuild/_config/KeywordsManager.py`) reads both
    `package.keywords` (legacy — it warns deprecation for internal callers)
    and `package.accept_keywords` through `grabdict_package(recursive=1,
    allow_wildcard=True, allow_repo=True, verify_eapi=False)`: wildcard atoms
    (`cat/*`, `*/*`) and `::repo` suffixes are first-class configuration-entry
    forms;
  - a configuration entry with no keyword tokens defaults to `~` plus each
    host `ACCEPT_KEYWORDS` token — a bare `cat/pkg` means "~arch";
  - `getMissingKeywords` documents the `**` semantics: a version with empty
    `KEYWORDS` (a live ebuild) reports `**` as the keyword that must be
    accepted;
  - configuration-atom-to-package matching runs through Portage's
    `ExtendedAtomDict` and `ordered_by_atom_specificity`, so the implementation
    should reuse that machinery rather than reimplement matching semantics;
  - still to verify in the QEMU spike (an implementation task): the exact
    acceptance computation behind `effective_keywords` (`ACCEPT_KEYWORDS` ∪
    configuration against the tree `KEYWORDS`, including `**` and slot-suffixed
    entries).
- **No breaking changes**: the `inspect_package` response only gains fields;
  no dependency, packaging, or deployment changes.