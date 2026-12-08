# mcp-gentoo

MCP server for Gentoo package management.

**Status:** foundation only — packaging, toolchain, and conventions are in
place. The server itself lands with the `mcp-server-base` change.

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
make check     # lint, types, unit tests, integration tests, doctor
make doc       # build this site
```

Unit tests do not require Gentoo or Portage; integration tests do.

## Pages

- [Deployment](deployment.md) — what ships under `deployment/`, the two
  configuration locations, and the reverse-proxy hostname constraint.
- [Logging](logging.md) — the stderr-only rule, the level from the
  environment, and the single setup module.
- [API Reference](api-reference.md) — generated from docstrings.
- Architecture Decision Records:
    - [0001 — Portage via system site-packages](adr/0001-portage-system-site-packages.md)
    - [0002 — stderr-only logging](adr/0002-stderr-only-logging.md)
    - [0003 — typed Portage facade](adr/0003-typed-portage-facade.md)
    - [0004 — ruff with T20](adr/0004-ruff-with-t20.md)
    - [0005 — MCP SDK 2.x](adr/0005-mcp-sdk-2x.md)