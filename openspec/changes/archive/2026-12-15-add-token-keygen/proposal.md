# Proposal

## Why

The service's bearer credential is a single static token the administrator
writes into `/etc/portage/mcp-gentoo.toml` by hand; `docs/deployment.md`
documents rotation as "a file replacement plus a restart", with no tooling to
generate a strong value or place it safely. A dedicated utility removes the
hand-editing step: generate a cryptographically random credential, save it
into the configuration file, and report the outcome — success or the reason
for failure — without ever printing the credential itself.

This change introduces spec-level behavior (one new capability); it is not
pure tooling.

## What Changes

- New console utility `mcp-gentoo-keygen`, source in the new package
  `src/mcp_gentoo_keygen/`: generates a cryptographically secure bearer
  credential and saves it into the target configuration file's `server.token`,
  preserving the rest of the file.
- `-C, --config PATH` option on the utility (default
  `/etc/portage/mcp-gentoo.toml`); the server's existing `--config` gains the
  `-C` short alias so both entry points accept the same flag.
- Replacement semantics: a real existing credential triggers an interactive
  confirmation on a TTY; the committed development placeholder is replaced
  without asking; `-f, --force` replaces without asking; with a non-TTY stdin
  the utility proceeds without asking — reports still go to stderr.
- Refusals, each reported with its reason and a non-zero exit: the
  configuration file is missing (the message names where it should be), the
  file is unusable (not valid TOML, no `server.token` key), or the file cannot
  be written.
- The credential value is never printed or logged; success and failure
  reports go through the project's stderr logging (ADR 0002 convention;
  `logging_setup` stays the only logging-configuring module, ADR 0018).
- The development placeholder string gains a single home: a constant in
  `src/mcp_gentoo/config.py`, reconciled against
  `deployment/config.example.toml` by a test.
- Docs: the rotation section of `docs/deployment.md` points at the utility.

## Capabilities

### New Capabilities

- `credential-generation`: the `mcp-gentoo-keygen` utility — credential
  generation, in-place configuration write, replacement confirmation, refusal
  and reporting behavior, and non-disclosure of the credential value.

### Modified Capabilities

None. The `authorization` capability's requirements are unchanged: it governs
runtime access control, and a minting utility plus a `-C` flag alias do not
alter any of its requirements.

## Impact

- New code: `src/mcp_gentoo_keygen/` and unit tests under `tests/unit/`. No
  MCP tool is added or changed — the README tools catalog and `tests/prompts/`
  are untouched.
- `pyproject.toml`: the wheel packages gain `src/mcp_gentoo_keygen`;
  `[project.scripts]` gains `mcp-gentoo-keygen`. No new runtime dependency —
  `secrets`, `tomllib`, and `argparse` are stdlib (verified: the only runtime
  dependency today is `mcp`).
- `src/mcp_gentoo/__main__.py`: `-C` short alias on the existing `--config`
  (verified: the option already exists, defaulting to the production path).
- `src/mcp_gentoo/config.py`: new `DEV_PLACEHOLDER_TOKEN` constant (verified:
  the placeholder string exists only in `deployment/config.example.toml` and
  the docs today).
- Conventions touched: logging (the utility reports through
  `mcp_gentoo.logging_setup`; ruff T20 forbids `print()` in `src/`);
  packaging (new package and console script); deployment docs (rotation);
  secrets (the credential is never disclosed; the configuration stays outside
  the repository).
- Environment constraints, verified against the repository rather than
  assumed: the server already accepts `--config` with
  `/etc/portage/mcp-gentoo.toml` as its default, so the server-side change is
  the alias only; `mcp_gentoo/__init__.py` carries no heavy imports, so the
  utility can reuse the config module's constants; the production
  configuration is root-owned and lives outside the repository
  (`docs/deployment.md`), so the utility needs write access where it runs and
  never creates the configuration file itself — the project ships artifacts,
  it does not deploy, and the Makefile never mutates the host (no Makefile
  target for the production path).