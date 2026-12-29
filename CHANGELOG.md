# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.8.0] - 2026-12-29

The first formal release. Everything below accumulated from the project's
foundation through this release; the entry summarizes the whole history by
capability domain rather than as a chronological list of changes.

### Server and service lifecycle

- Streamable HTTP MCP server with a static bearer-token gate and an
  unauthenticated health route
  ([ADR 0006](docs/adr/0006-static-token-authorization.md)).
- Administrator-chosen bind address — loopback by default, or a specific
  address, `all` / `0.0.0.0` / `::`, or an interface name; the Host/Origin
  allowlist derives from the bind, and wildcard and interface binds run
  without the filter with the bearer token as the only gate
  ([ADR 0037](docs/adr/0037-administrator-chosen-bind-address.md),
  [ADR 0038](docs/adr/0038-wildcard-bind-vocabulary.md)).
- Shutdown drain: idle streams end and active tools finish
  ([ADR 0029](docs/adr/0029-shutdown-drain.md)); the stop additionally
  interrupts the tracked runs — the journal record is finalized, the process
  group is killed bounded, and the interruption is discoverable after the
  restart ([ADR 0039](docs/adr/0039-interrupt-runs-on-shutdown.md)).
- Stderr-only logging with five tiers and per-call tracing
  ([ADR 0002](docs/adr/0002-stderr-only-logging.md),
  [ADR 0018](docs/adr/0018-service-logging.md)).
- Portage compatibility gate at startup — API drift surfaces as an
  actionable report
  ([ADR 0023](docs/adr/0023-portage-compat-gate.md)).

### Configuration

- The single TOML configuration file is the single source of served values:
  strict loader, unit-suffix notation, sentinel tool defaults
  ([ADR 0033](docs/adr/0033-config-single-source-and-unit-notation.md)).
- The data directory is protected automatically
  ([ADR 0022](docs/adr/0022-data-directory-and-automatic-protection.md)).

### Package inspection, search, and diagnostics

- `inspect_package` — what the tree and the installed database know about a
  package, including live-ebuild properties.
- `search_packages` — a regular expression over the tree, the installed
  database, the orphans, a package set, or the host's env configuration.
- Dependency reports — BDEPEND, DEPEND, RDEPEND, PDEPEND, IDEPEND.
- `list_package_files` — installed records and runtime detection.
- Build diagnostics — the work-directory map and the ebuild-source map.

### Installation, removal, and maintenance

- Asynchronous install, update, and pretend runs over atoms and sets, one
  run at a time, with status and cancel
  ([ADR 0024](docs/adr/0024-installation-run-model.md)).
- Two-phase package removal — the check resolves the exact packages and
  journals their file lists; the unmerge removes the chosen set
  ([ADR 0025](docs/adr/0025-two-phase-package-removal.md)).
- The depclean contract — a pretend check, then removal, with one status
  spanning both phases
  ([ADR 0030](docs/adr/0030-the-depclean-contract.md)).
- Config-file updates — list, diff, draft merge, and resolve of pending
  `._cfg` conflicts after updates
  ([ADR 0027](docs/adr/0027-config-update-write-boundary.md)).

### Host configuration

- USE flags — metadata and discovery, plus `flag_on` / `flag_off` / `flag_rm`
  per package or host-wide.
- Package sets, keywords, masks, and licenses, including license groups.
- `package.env` management — env files and their atom assignments
  ([ADR 0028](docs/adr/0028-package-env-write-boundary.md)).
- The effective Portage environment report; profile list, describe, and set
  ([ADR 0020](docs/adr/0020-profile-management-boundaries.md)).
- Repositories — list, available catalog, add by name or URL, remove, and
  background sync with status
  ([ADR 0010](docs/adr/0010-repository-write-boundary-and-sync-guard.md)).

### Journal and history

- The session audit journal — sessions, every recorded call with its full
  stored payload, and comments
  ([ADR 0021](docs/adr/0021-session-audit-journal.md)); every host writer is
  gated and journaled
  ([ADR 0032](docs/adr/0032-the-session-gate-boundary.md)).
- Package install and uninstall history from the emerge log.
- Host-local timestamps with offset
  ([ADR 0031](docs/adr/0031-host-local-timestamps.md)).

### System information and sources

- Host information — OS, hardware, storage, SMART, and network reports.
- Toolchain listing and version selection
  ([ADR 0016](docs/adr/0016-toolchain-orchestration-subprocess.md)).
- GLEP 42 news — list, read, mark, and count
  ([ADR 0015](docs/adr/0015-news-write-boundary.md)).
- `fetch_url` — outbound http, https, and ftp with the scheme allowlist
  re-checked at every redirect hop.
- Package source extraction, and the package-documentation map and reader.

### Filesystem

- The file tools — stat, list, read, create, edit, delete, rename, copy,
  chown, chmod — and background file search with status
  ([ADR 0013](docs/adr/0013-filesystem-sandbox-removal.md) for the
  interim-guard model).
- The protection model — hard-coded rules plus configurable extra patterns.

### Packaging and deployment

- The Gentoo overlay under `deployment/gentoo/` — the live ebuild
  `app-admin/mcp-gentoo` plus the `dev-python` ebuilds the main tree lacks
  (`mcp`, `mcp-types`, `sse-starlette`)
  ([ADR 0026](docs/adr/0026-gentoo-packaging.md)).
- The systemd unit, the credential bootstrap through `mcp-gentoo-keygen`,
  and the CONFIG_PROTECT-protected configuration.

### Quality and process infrastructure

- The QEMU test environment — a real Gentoo VM with a golden image, where
  the integration suite runs
  ([ADR 0014](docs/adr/0014-qemu-test-environment.md)).
- CI — lint, strict types, unit tests, pip-audit, CodeQL, and Dependabot
  ([ADR 0034](docs/adr/0034-ci-test-tier-placement.md)).
- The documentation site — per-capability contracts, query conventions,
  deployment and logging, and the ADRs, built with mkdocs `--strict`.
- The change process — branch-per-change with PR integration
  ([ADR 0035](docs/adr/0035-git-branch-workflow.md)), agent-assisted merging
  under operator gates
  ([ADR 0036](docs/adr/0036-agent-assisted-merging.md)), and the gated
  release process this release lands through
  ([ADR 0040](docs/adr/0040-release-process.md)).