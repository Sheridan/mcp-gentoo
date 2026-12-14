# Proposal

## Why

Packages in Gentoo are distributed under various licenses, and Portage
requires explicit acceptance before installing a package whose license is not
in `ACCEPT_LICENSE`. The host's license acceptance is currently managed only
by hand-editing `/etc/portage/package.license` and `make.conf`; the MCP
server has no tools for it. An LLM client that needs to install a package
(e.g. `sys-kernel/linux-firmware` with its `linux-fw-redistributable` license)
cannot accept or decline the required license through the server.

## What Changes

- New capability `package-license` with nine tools:
  - `accept_license` / `decline_license` — accept or decline a specific
    license, globally (`*/*`, the default) or per-package (optional `atom`)
  - `accept_license_group` / `decline_license_group` — same for license
    groups (`@GROUP` tokens)
  - `list_licenses` — every license known to the configured repositories
    (merge of all `licenses/` directories) with its acceptance status
  - `list_license_groups` — every license group merged from all repositories'
    `profiles/license_groups` files
  - `list_configured_licenses` — what `/etc/portage/package.license` carries
  - `show_license` — the text of one license (base repository first, then
    overlays)
  - `show_license_group` — a group's raw members and its fully expanded
    license list
- Write tools maintain the two-state model: a license is either accepted or
  declined; Portage's implicit "undefined" is treated as declined but is never
  written — every call records a definite state.
- License names and group names are validated against the repositories before
  a write or a show; an unknown name is refused with `license_not_found` /
  `group_not_found`.
- New adapter module `portage_licenses.py` (the sanctioned Portage-access
  boundary) and handler module `package_licenses.py` (the
  `package_keywords` pattern: thin handler, decisions in the adapter).

This change introduces spec-level behavior (new tools, new configuration
family). It is not pure tooling.

## Capabilities

### New Capabilities

- `package-license`: Management of the host's license acceptance: accepting
  and declining licenses and license groups in `/etc/portage/package.license`
  (globally or per package), listing the licenses and groups the repositories
  carry with their status, showing a license's text and a group's composition,
  and listing what the configuration carries. Follows the
  `package-keywords` / `package-masking` conventions: one configuration record
  per target, consolidation of scattered records, single-file-to-directory
  migration, session journal for writes.

### Modified Capabilities

(none — no existing spec's requirements change)

## Impact

- **New code**: `src/mcp_gentoo/portage_licenses.py` (adapter),
  `src/mcp_gentoo/package_licenses.py` (handler), registered in `server.py`.
- **Portage access**: the adapter reads `licenses/` directories,
  `profiles/license_groups` files, and the effective `ACCEPT_LICENSE`; it
  writes `/etc/portage/package.license` through the shared
  `config_files.py` machinery (scan, plan, atomic write, migration). The
  Portage-touching reads follow ADR 0003 (typed adapter, lazy imports).
- **Conventions**: logging through the project's stderr setup; ruff T20;
  mypy strict; unit tests independent of Gentoo (fakes), integration tests
  with real Portage under an isolated config root.
- **Docs**: a new `docs/package-license.md` capability page and the README
  tools section (new "Host configuration" block or its own domain block).
- **Tests**: `tests/prompts/` review task per the project rule (new tools
  change the prompt surface).
- **Environment constraints verified on the target host**: Portage 3.0.83
  reads `/etc/portage/package.license` through
  `portage.package.ebuild._config.LicenseManager` (file or directory,
  `grabdict_package` with wildcard and repo support); `*/*` entries are
  merged into the global `ACCEPT_LICENSE` by `extract_global_changes`;
  license groups are defined in per-repository `profiles/license_groups` and
  merged across repositories by `LicenseManager._read_license_groups`; the
  host carries 10 repositories under `/var/db/repos/` and 661 license files
  in the gentoo tree.