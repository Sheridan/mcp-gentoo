# mcp-gentoo

MCP server for Gentoo package management.

**Status:** foundation only — packaging, toolchain, and conventions are in
place. The server itself lands with the `mcp-server-base` change; `make run`
says so until then.

## Gentoo only — and why

The server talks to Portage through its Python library, and `portage` is never
installed from PyPI. A PyPI-installed copy resolves its data paths inside the
virtual environment (`.venv/lib/portage`, `/share/portage/config`), where
nothing exists; only the system copy resolves to the real `/usr/lib/portage`
and `/usr/share/portage/config`
(see `docs/adr/0001-portage-system-site-packages.md`).

The development venv therefore has to see the system site-packages:

```console
make install    # creates .venv with --system-site-packages, syncs, runs the preflight
```

A plain `uv venv` cannot run the project: `import portage` fails outright, and
even if a PyPI `portage` were installed instead, it would look in the wrong
places. `make doctor` (`tools/check_env.py`) turns this environment failure
mode into a clear, actionable error instead of a confusing runtime crash.

## Development

All base operations go through the `Makefile` — the single entry point, a thin
wrapper over `uv` and `ruff` with no build logic of its own:

| Command | What it does |
|---|---|
| `make install` | venv with `--system-site-packages` + dependencies + preflight |
| `make lint` / `make format` | ruff check / reformat + autofix |
| `make typecheck` | mypy (strict) |
| `make test` / `make test-unit` / `make test-integration` | pytest suites |
| `make check` | everything above, including `make doctor` |
| `make doc` | build the documentation site (mkdocs) |
| `make clean` | empty `trash/` (scratch dir + tool caches) |
| `make doctor` | verify this environment can support the project |

Unit tests do not require Gentoo or Portage; integration tests do. Scratch
files and tool caches live under `trash/` (gitignored); `make clean` empties
it. `.venv` stays at the project root on purpose.

## Configuration and secrets

One TOML file, two known locations: development reads
`deployment/config.example.toml` (every key documented, obviously non-secret
placeholder credential); production reads `/etc/portage/mcp-gentoo.toml`,
created by the administrator. Secrets never live in the repository. See
`docs/deployment.md`.

## Logging

All logging goes to stderr — the service runs under systemd and journald
collects stderr. The level comes from the `MCP_GENTOO_LOG_LEVEL` environment
variable. See `docs/logging.md`.