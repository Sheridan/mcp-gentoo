# Design

## Context

See proposal.md — Why. The constraints below were verified against the target
host (Gentoo, Portage 3.0.83) during exploration, not assumed:

- `LicenseManager` (`portage/package/ebuild/_config/LicenseManager.py`) loads
  user configuration through
  `grabdict_package(os.path.join(abs_user_config, "package.license"),
  recursive=1, allow_wildcard=True, allow_repo=True, verify_eapi=False)` —
  the same loader shape as the keyword family. Wildcard atoms (`cat/*`,
  `*/*`) and `::repo` suffixes are first-class configuration-entry forms.
- `*/*` entries are special: `extract_global_changes` pops the `*/*` map and
  appends its tokens to the global `ACCEPT_LICENSE`
  (`config.py:841-846`). So a `*/* <license>` record in `package.license` is
  exactly "add `<license>` to the global accept list".
- Per-package entries are matched through `ExtendedAtomDict` +
  `ordered_by_atom_specificity` (`_getPkgAcceptLicense`): the package's
  `LICENSE` is intersected with `ACCEPT_LICENSE` plus the matching
  `package.license` tokens.
- Acceptance semantics in `get_pruned_accept_license` / `getMissingLicenses`:
  `*` accepts every license the package carries, `-*` clears the accepted
  set, `-<license>` discards one license, a bare `<license>` is accepted when
  the package carries it. A license the host never mentions is simply not in
  the accepted set — Portage's implicit "undefined".
- License groups live in per-repository `profiles/license_groups` files and
  an optional `/etc/portage/license_groups`. `LicenseManager._read_license_groups`
  merges them with `setdefault(k, []).extend(v)` — the same group defined in
  several repositories unions its members. Members may reference other groups
  (`@GPL-COMPATIBLE`); `_expandLicenseToken` resolves them recursively with a
  circular-reference guard and keeps an undefined group as a bare `@NAME`
  token. In `package.license` a group is written as `@NAME` (or `-@NAME`) and
  expanded by Portage at read time — the file never stores the expansion.
- The host carries 10 repositories under `/var/db/repos/` (gentoo, guru,
  rion, yandex, …); the gentoo tree carries 661 license files; several
  repositories define overlapping groups (`FREE`, `BINARY-REDISTRIBUTABLE`,
  `FSF-APPROVED`) that Portage merges.
- `grabdict` / `grabdict_package` skip `#` lines and normalise whitespace but
  return no line provenance — consolidation and migration need file+line
  reporting, so the implementation parses lines itself (the
  `config_files.py` scanner already does this for the keyword/mask families).
- Precedents in the codebase: `config_files.py` (the shared scan/plan/render/
  atomic-write/migration machinery for the `/etc/portage` config families),
  `package_keywords.py` + `portage_keywords.py` (the thin-handler/adapter
  split, consolidation, wildcard gates, session journal), ADR 0003 (typed
  Portage facade, boundary audit in `tests/unit/test_portage_boundary.py`),
  ADR 0009 (configuration data is written by direct atomic file I/O; the
  loader is the only reader).

## Goals / Non-Goals

**Goals:**

- The nine tools of the specs, with statuses written as English instructions
  for LLM readers.
- The definite two-state write invariant (accepted XOR declined, never both,
  never left undefined), crash-safe, reusing `config_files.py`.
- Repository-merge discovery of license names and groups, and honest status
  evaluation that reuses Portage's own license semantics rather than
  reimplementing them.
- Unit coverage with no Portage (tmp directories, injected fakes); real
  Portage coverage in `tests/integration`.

**Non-Goals:**

- Managing `ACCEPT_LICENSE` in `make.conf` or any profile file — the global
  baseline stays the administrator's job; the tools only write
  `package.license`. (A `*/*` record is the tool's global lever and is
  merged into `ACCEPT_LICENSE` by Portage itself, not by us editing the
  file.)
- Deciding *which* license a package needs at install time — that is the
  future package-management work; this change configures acceptance.
- Editing `license_groups` definitions — groups are read-only inputs; the
  tools accept/decline existing groups, they do not author them.
- Pagination for the listing tools — the results are bounded by the host's
  repository license inventory (the `list_sets` precedent); a 661-entry list
  is returned in full.
- Per-version acceptance resolution in the read tools — `list_licenses`
  reports one host-level status per license name.

## Decisions

### 1. Write boundary: direct atomic file I/O — ADR 0009 applied, no new ADR

`package.license` records are configuration data (atom + license tokens per
line, Portage's `grabdict_package` the only reader), and `emerge` has no
command that edits license configuration — the ADR 0009 rationale maps
one-to-one (identical to the keyword family). Every file edit goes through
the shared `config_files.py` machinery: line scanner with file+line
provenance, per-file edit plan, tempfile + `os.replace` atomic writes, and
the crash-safe file→directory migration. No new ADR: the boundary decision is
an existing one applied to a new configuration family.

Alternatives considered:

- **`emerge` subprocess** — rejected: cannot express the operations at all.
- **A Portage write API** — rejected: `LicenseManager` is read-only; Portage
  exposes no public writer for license configuration.

### 2. Module layout: handler `package_licenses.py` + adapter `portage_licenses.py`

- `src/mcp_gentoo/portage_licenses.py` — the adapter: `package.license` scan
  and line-level editing (both forms, file+line provenance) on
  `config_files.py`; repository license/group discovery (merge of `licenses/`
  dirs and `profiles/license_groups`); license-status evaluation and group
  expansion; atom validation. Only this file and the existing adapters may
  import `portage`; `tests/unit/test_portage_boundary.py` sanctions it as a
  new adapter file.
- `src/mcp_gentoo/package_licenses.py` — the thin handler module: tool
  schemas, `_TOOL_HANDLERS` + `register(server)` exactly like
  `package_keywords`, result shaping to the JSON contract, session journal.
  No `portage` import.

Config-root resolution follows the keyword-adapter precedent:
`MCP_GENTOO_PORTAGE_CONFIG_ROOT` (default `/`) — integration tests run against
an isolated root, so the real `/etc/portage` is never a test target.

### 3. The definite two-state model

Portage has three license states (undefined / accepted / declined); the tools
expose two (accepted / declined) and treat undefined as declined, but never
write an undefined record. Concretely, for a target `(atom, license)` pair:

- `accept_license` writes `<license>` and removes any `-<license>` record for
  the same atom — the pair ends in exactly the accepted form.
- `decline_license` writes `-<license>` and removes any `<license>` record
  for the same atom — the pair ends in exactly the negated form.

The opposite-form removal is what makes the round trip converge and is the
observable content of the "definite state" spec requirement. Groups follow the
same rule with the `@`-prefixed token (`@GROUP` / `-@GROUP`). The `*` and `-*`
tokens are accepted as license/group arguments (`accept_license("*")` →
`*/* *`, `decline_license("*")` → `*/* -*`) under the same rule.

Alternatives considered:

- **Leave undefined records alone on decline** — rejected: the product
  decision is definiteness; a declined license must carry an explicit record,
  and the explicit `-<license>` begins to bite the moment a broader acceptance
  (`*` in `ACCEPT_LICENSE` or a `*/* *` record) exists.

### 4. Repository discovery and merge

The adapter resolves the configured repositories (through the settings
snapshot's repository configuration, the same source the repository tools
use) and, for each, reads `<repo>/licenses/` (license names) and
`<repo>/profiles/license_groups` (group definitions), plus the optional
`/etc/portage/license_groups`. License names and groups are merged across
repositories (union; same group name unions its member tokens), mirroring
`LicenseManager._read_license_groups`. The scan is plain file I/O; only the
settings snapshot touches Portage.

### 5. Status evaluation reuses Portage's license semantics

`list_licenses` reports one host-level status per license name. Rather than
reimplement the `*` / `-*` / `-<license>` / `<license>` algebra, the adapter
evaluates against the host's effective accept list — the global
`ACCEPT_LICENSE` as Portage computes it (which already folds in the `*/*`
`package.license` records via `extract_global_changes`). The evaluation is
Portage's own pruning logic; a license not in the accepted set is reported
`declined` (the undefined-as-declined rule). The settings snapshot is built
the same way `portage_read` builds it (config root from the env override), so
an isolated-root integration run exercises the real path.

### 6. Group expansion reuses Portage's resolver

`show_license_group` returns the raw merged members and the fully expanded
concrete-license list. Expansion resolves nested `@GROUP` references with the
circular-reference guard and keeps an undefined nested group as a bare token —
Portage's `_expandLicenseToken` semantics. The adapter drives the same
expansion (through the settings snapshot's license manager or a faithful
reimplementation pinned by the integration tests) so the displayed expansion
matches what Portage would accept.

### 7. Validation against the repositories

Before any write or show, the name is validated against the discovered
inventory: a license must appear in some repository's `licenses/` directory, a
group in some `license_groups` definition. An unknown name refuses the call
(`license_not_found` / `group_not_found`) with nothing modified. This is the
product decision from exploration — validate against the real inventory, not a
hardcoded list.

### 8. Base-repository precedence for `show_license`

`show_license` reads the license text from the base repository's `licenses/`
directory when it carries the license, otherwise from the first overlay that
does. The base repository is the host's main/first configured repository (the
gentoo tree in practice); overlays are the remaining repositories in
configuration order. The first match wins; the result names the repository it
read from so the client knows the source.

### 9. Atom grammar: global default, per-package support

The `atom` parameter defaults to `*/*` and accepts the configuration-entry
forms Portage's license loader accepts (plain `category/package`, operator and
version-pinned atoms). The tool docstrings recommend the global default. A
malformed atom refuses with `invalid_atom`. Unlike the keyword family,
`*/*` is a first-class *target* here (it is the global lever), so it is never
refused as input; category wildcards (`cat/*`) are accepted as the loader
accepts them.

### 10. Concurrency

Scan-modify-write runs under a module lock (one hold per call, the
`_PORTAGE_LOCK` precedent). No Portage database lock is taken — configuration
files are not the package database. Concurrent `emerge` reads see whole files:
every write is an atomic `os.replace`.

### 11. Statuses and response shape

The mutation contract follows `package_keywords`: top-level `status`/`reason`.
Call-level statuses: `ok`, `no_active_session`, `empty_parameter`,
`invalid_atom`, `license_not_found`, `group_not_found`,
`migration_blocked_by_wildcards`. Per-call result detail for the write tools:
`added`, `already_present`, and the opposite-form removal reported with
file+line provenance; `consolidated_from` for scattered records. Every reason
is a full English sentence stating what happened and what to do next; the
vocabulary is fixed in the handler docstrings so prompt review has a single
source. The read tools return their data flat (`licenses`, `groups`,
`entries`, `text`, `members`+`licenses`).

## Risks / Trade-offs

- [Status evaluation depends on Portage's effective `ACCEPT_LICENSE`, which
  folds in `*/*` records] → this is the intended semantics (a `*/*` record is
  the global lever); the integration tests pin it against real Portage.
- [Group expansion diverges from Portage's resolver] → the adapter reuses
  Portage's expansion semantics and the integration tests cross-check the
  displayed expansion against `LicenseManager` on the real host.
- [Repository inventory changes between calls (sync, new overlay)] → every
  read rebuilds the inventory; a write validates against the inventory read in
  the same call, so a race cannot validate against a stale list.
- [A declined `-<license>` record has no visible effect until a broader
  acceptance exists] → accepted limitation (the product decision); the record
  is the explicit intent and begins to bite when `*` or `*/* *` is present.
- [Migration crash window — the path briefly exists as neither a complete file
  nor directory] → the shared `config_files.py` hidden-backup + orphan-recovery
  machinery handles it; exercised by unit tests with injected failures.
- [661-license list is large for one response] → returned in full (the
  `list_sets` precedent); pagination is a non-goal and can be added later
  without changing the contract.

## Migration Plan

1. Adapter (`portage_licenses.py`): `config_files.py`-based scan/edit of
   `package.license`, repository license/group discovery, status evaluation,
   group expansion; unit tests with injected fakes (no Portage).
2. Handler (`package_licenses.py`): the nine tools, response shaping, session
   journal; registered in `server.py`.
3. Integration tests in `tests/integration` under an isolated config root,
   including migration, consolidation, the definite-state round trip, the
   wildcard/group cases, and status evaluation against real Portage.
4. `docs/package-license.md` capability page and the README tools section;
   `tests/prompts/` review for the nine tools; `make check` green after the
   last task.

Rollback: the tools are additive and the edits are line-level with recorded
provenance (`consolidated_from`), so no configuration content is ever lost;
the migration backup is removed only after verified preservation.