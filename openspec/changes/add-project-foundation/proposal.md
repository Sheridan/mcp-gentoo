# Proposal

## Why

The repository currently contains only a `LICENSE`, a one-line `README.md`, and an initialized `openspec/`
directory. There is no source tree, no packaging, no toolchain, and no written-down conventions. Without a
single agreed foundation, every subsequent change would re-litigate layout, linting, packaging, and logging
discipline, and two non-obvious constraints discovered during exploration would silently break the server:

- **Portage must be imported from the system site-packages, not installed from PyPI.** Verified empirically:
  a venv-installed `portage==3.0.83` resolves `PORTAGE_BASE_PATH` to `.venv/lib/portage` and `GLOBAL_CONFIG_PATH`
  to `/share/portage/config`, neither of which exists. `uv venv --system-site-packages` resolves all paths to the
  real `/usr/lib/portage` and `/usr/share/portage/config`.
- **A daemon must never write to stdout.** The server runs as a systemd service logging to journald via stderr;
  stray stdout writes are untraceable in production.

Recording these now, as conventions and ADRs, prevents the next contributor from re-deriving them the hard way.

## What Changes

- Adopt **uv + `pyproject.toml` (PEP 621)** as the single dependency and build center. No `requirements.txt`,
  no `setup.py`.
- Establish the directory layout: `src/`, `tests/unit/`, `tests/integration/`, `docs/`, `docs/adr/`, `tools/`,
  `deployment/`, `trash/`.
- Adopt **ruff** for both linting and formatting, replacing black, isort, and flake8 with one tool. Enable
  flake8-print (`T20`) for `src/` so that `print()` cannot pass the linter.
- Adopt **mypy in strict mode**, requiring type annotations across the codebase.
- Provide a **Makefile** as the single entry point for all base operations (`install`, `lint`, `format`,
  `test`, `test-unit`, `test-integration`, `doc`, `clean`, `release`, `check`).
- Add `.gitignore` and a secret-handling rule: credentials, keys, and personal data never live in the repository.
  Production configuration lives at `/etc/portage/mcp-gentoo.toml`, created by the administrator; the repository
  ships `deployment/config.example.toml` with an obviously non-secret placeholder.
- Add a minimal `AGENTS.md` pointing at the conventions rather than restating them.
- Establish documentation rules: Markdown, English, and partly generated from code docstrings.
- Add the first Architecture Decision Records under `docs/adr/`, capturing the decisions made during exploration
  that this change depends on.
- Establish the logging discipline: all logging goes to stderr, level taken from the environment.

This change produces **no MCP-facing behavior**. It creates packaging, tooling, conventions, and the logging
foundation — but no server, no tools, and no package-management logic.

## Capabilities

### New Capabilities

None. This change is pure tooling, scaffolding, and documentation. No spec-level behavior is introduced or
changed, so it sets `skip_specs: true` rather than inventing a requirement to satisfy validation.

### Modified Capabilities

None. `openspec list --specs` returns an empty inventory for this project.

## Impact

**New files and directories**

- `pyproject.toml`, `uv.lock` — packaging and tool configuration (ruff, mypy) in one place
- `Makefile` — base operations
- `.gitignore` — excludes `trash/`, `.venv/`, secrets, and local config
- `AGENTS.md` — minimal agent-facing conventions
- `src/`, `tests/unit/`, `tests/integration/`, `docs/`, `docs/adr/`, `tools/`, `deployment/`, `trash/`
- `docs/adr/0001-*.md` and following — decisions recorded during exploration

**No runtime code.** Nothing is importable or executable as a server after this change lands.

**Decisions locked here that later changes depend on**

| Decision | Value | Recorded in |
|---|---|---|
| Language / packaging | Python, uv, PEP 621 | `pyproject.toml` |
| Lint + format | ruff (incl. `T20`) | `pyproject.toml` |
| Type checking | mypy strict | `pyproject.toml` |
| Portage access | system site-packages, never PyPI | ADR |
| Logging target | stderr only, level from env | ADR |
| MCP SDK | official `mcp` 2.x | ADR |

**Downstream**

`mcp-server-base` builds directly on this foundation: it assumes `src/` layout, the ruff/mypy configuration,
the Makefile targets, and the stderr-logging rule established here.

**Environment constraints discovered**

- Host runs Gentoo 2.18, Portage 3.0.83, Python 3.14.10, uv 0.13.5.
- Portage 3.x reorganized its Python API: `portage.repo` and `portage.portdb` no longer exist at the top level.
  The current surface is `portage.repository`, `portage.dbapi.portdb`, `portage.package`, `portage._sets`,
  `portage.sync`. Most published tutorials and examples are stale and must not be followed.