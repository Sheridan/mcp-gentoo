# mcp-gentoo

MCP server for Gentoo package management.

**Status:** the first formal release. The server is in place — Streamable
HTTP transport, bearer-token gate, configured-address bind (loopback by
default), health route, and the systemd service artifact — and the package
capabilities have landed: inspection, search, files, dependencies, USE
flags, sets, keywords, masks, licenses, profiles, repositories, news,
toolchains, source extraction, documentation, the session journal,
asynchronous package installation and set updates with their build
diagnostics ([ADR 0024](adr/0024-installation-run-model.md)), two-phase
package removal ([ADR 0025](adr/0025-two-phase-package-removal.md)),
dependency cleaning ([ADR 0030](adr/0030-the-depclean-contract.md)),
config-file update resolution, package.env management, and the session and
package history tools.

## Gentoo only

The server imports Portage's Python library, which must come from the system
site-packages — never from PyPI. The development venv is therefore created
with `--system-site-packages` (a flag `make install` owns), and the project
runs on Gentoo only. Rationale and evidence:
[ADR 0001](adr/0001-portage-system-site-packages.md). `make doctor` verifies
the environment and fails fast with an actionable message when it cannot
support the project.

## Running the checks

Everything goes through the `Makefile`:

```console
make install   # venv with --system-site-packages + dependencies + preflight
make check     # lint, types, unit tests, doctor
make qemu_test # the integration tier, in the QEMU VM (needs KVM)
make doc       # build this site
```

Unit tests do not require Gentoo or Portage. The integration suite never
runs on the host: it starts the real server over HTTP inside the QEMU VM
(`make qemu_test`, [ADR 0014](adr/0014-qemu-test-environment.md)) against
real Gentoo. The packages such tests may touch are curated in
`tests/packages_for_tests` (see [Test packages](test-packages.md)).

## Pages

- [Access model](access.md) — the credential gate, the binary access model
  and its accepted risk, and why the transport is HTTP and not stdio.
- [Package inspection](package-inspection.md) — the `inspect_package` tool:
  arguments, response shape, and what each field means.
- [Package files](package-files.md) — the `list_package_files` tool:
  installed records, runtime detection, and what each entry's status means.
- [Package installation](package-installation.md) — the installation
  capability: asynchronous install and update runs, the single slot and
  its guards, the status states, the failure vocabulary, and the
  fail-fast loop.
- [Build diagnostics](package-build-diagnostics.md) — the two read-only
  maps of build evidence: the work directory and the ebuild sources.
- [Host information](host-information.md) — the five `get_*_info` tools:
  OS, hardware, storage, SMART, and network reports, and the section-status
  vocabulary every one of them speaks.
- [Deployment](deployment.md) — what ships under `deployment/`, the two
  configuration locations, the credential, the systemd unit, and the
  reverse-proxy hostname constraint.
- [Logging](logging.md) — the level from the `[logging]` config key, the five
  tiers, per-call tracing, and the single stderr handler.
- [Test packages](test-packages.md) — the curated list integration tests
  may operate on, the safety property an entry must satisfy, and the subset
  guard.
- [Portage API traps](portage-api-traps.md) — the four Portage 3.x API
  traps verified against the target host, and their resolutions.
- [API Reference](api-reference.md) — generated from docstrings.
- Architecture Decision Records:
    - [0001 — Portage via system site-packages](adr/0001-portage-system-site-packages.md)
    - [0002 — stderr-only logging](adr/0002-stderr-only-logging.md)
    - [0003 — typed Portage facade](adr/0003-typed-portage-facade.md)
    - [0004 — ruff with T20](adr/0004-ruff-with-t20.md)
    - [0005 — MCP SDK 2.x](adr/0005-mcp-sdk-2x.md)
    - [0006 — static-token authorization](adr/0006-static-token-authorization.md)
    - [0007 — the read/write split, applied](adr/0007-read-write-split-applied.md)