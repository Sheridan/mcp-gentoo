# Design

## Context

See proposal.md — Why. The current state that shapes the approach:

- The credential lives under `server.token` in a comment-heavy TOML file
  (production `/etc/portage/mcp-gentoo.toml`, development
  `deployment/config.example.toml`); `src/mcp_gentoo/config.py` is strictly
  read-only validation — there is no writer anywhere in the codebase.
- The server entry point already accepts `--config` with the production path
  as its default (verified in `src/mcp_gentoo/__main__.py`).
- The placeholder string `dev-placeholder-not-a-real-token` exists only in
  `deployment/config.example.toml` and the docs — no code constant (verified
  by search).
- `src/` is under ruff T20 (no `print()`); the only logging-configuring
  module is `mcp_gentoo.logging_setup` (ADR 0018, stderr-only per ADR 0002).
- `mcp_gentoo/__init__.py` carries no heavy imports, so importing
  `mcp_gentoo.config` from another package is cheap (verified).

## Goals / Non-Goals

**Goals:**

- A single-purpose utility that mints a credential, saves it in place, and
  reports the outcome — success or the reason for failure — through the
  project's stderr logging convention.
- Behavior consistent with the existing security posture: the credential is
  never disclosed, the config file stays outside the repository, and the
  utility never deploys or creates anything it did not find.

**Non-Goals:**

- No token rotation lifecycle beyond replacement (no expiry, no revocation —
  unchanged from the `authorization` capability).
- No config-file creation or repair: a missing or structurally unusable
  config is refused, not fixed.
- No Makefile target: the Makefile never mutates the host, and the
  production path lives in `/etc`. Development runs the console script
  directly (`uv run mcp-gentoo-keygen -C deployment/config.example.toml`).
- No MCP tool is added; the README tools catalog and `tests/prompts/` are
  untouched.

## Decisions

1. **Separate package `src/mcp_gentoo_keygen/` with a console script.**
   The user directed the location. It is a user-facing administrator utility,
   not a development helper: `tools/` is the T20-exempt home of dev helpers
   (`check_env.py`), while this utility lives under T20 and reports through
   logging like the rest of `src/`. Packaging: the wheel gains the package
   and `[project.scripts]` gains
   `mcp-gentoo-keygen = "mcp_gentoo_keygen.__main__:main"`. Alternative —
   a module inside `mcp_gentoo`: rejected, it couples the server package to
   a maintenance utility.

2. **The utility reuses `mcp_gentoo.config` and `mcp_gentoo.logging_setup`
   instead of duplicating their knowledge.** It imports
   `PRODUCTION_CONFIG_PATH` for the default target and calls
   `setup_logging` for its reports — ADR 0018 makes `logging_setup` the only
   logging-configuring module, and a second configurer would fork the
   convention. Alternative — standalone constants in the keygen package:
   rejected, two homes for one value drift.

3. **`DEV_PLACEHOLDER_TOKEN` becomes a constant in `mcp_gentoo/config.py`.**
   The placeholder is config-domain knowledge and sits beside the existing
   `PRODUCTION_CONFIG_PATH` / `DEVELOPMENT_CONFIG_PATH` constants; the
   keygen import in decision 2 then covers recognition without a second
   definition. Drift against the literal in `deployment/config.example.toml`
   is prevented by a unit test that parses the example and compares
   `server.token` to the constant. The example file itself keeps its literal
   — TOML cannot import constants.

4. **In-place line edit, not a TOML rewrite.** The config files are
   comment-heavy; `tomllib` is read-only and no TOML writer is a dependency,
   and a rewrite (tomli_w or hand-rolled serializer) would discard every
   comment and reorder keys — the admin's file is not ours to reformat.
   Approach: parse with `tomllib` first (refuse malformed files before any
   write), locate the `token` assignment inside the `[server]` section with
   an anchored matcher tolerant of whitespace and both TOML string-quote
   styles, replace that one line with a canonical `token = "<value>"`, and
   write atomically (temp file in the same directory, mode copied from the
   original, `os.replace`). Then re-parse and assert `server.token` equals
   the new value — the write is verified, not assumed. If the matcher cannot
   locate a `token` line in `[server]`, the run refuses (spec: unusable
   configuration) rather than guessing. Alternatives — full rewrite:
   rejected (comments lost); adding a writer dependency: rejected (one key
   does not justify a dependency).

5. **Credential format: `secrets.token_urlsafe(32)`** — 256 bits from the
   stdlib CSPRNG, URL-safe alphabet needs no TOML escaping, and the value
   passes the loader's credential validation (non-empty, no leading or
   trailing whitespace). Alternative — `token_hex`: equally valid, urlsafe
   is the idiomatic bearer-token shape.

6. **Confirmation semantics (decision (A) from exploration).** TTY + real
   credential + no `-f` → interactive prompt; decline leaves the file
   unchanged with a non-zero exit (the requested operation did not happen,
   and the report says the credential was not changed). The placeholder is
   replaced without asking — it protects nothing and must never reach
   production, so gating it would only train operators to answer yes.
   `-f` waives the prompt anywhere. Non-TTY proceeds without asking and
   reports as usual: a scripted rotation must never hang on an answer that
   can never come. Trade-off accepted: any actor with write access to the
   config can rotate the production credential silently — that actor is
   root/admin, which already controls the service entirely.

7. **The credential is never printed; reports go through logging.** T20
   forbids `print()` in `src/`, and ADR 0002 keeps service output on stderr;
   the spec's non-disclosure requirement then holds by construction. The
   admin retrieves the credential from the config file (root-owned, `0600`
   per docs/deployment.md). Alternative — print the token once to stdout for
   convenience: rejected, it adds an exposure surface (terminal scrollback,
   session logs, CI output) with no benefit.

8. **The server change is the `-C` alias only.** `--config` already exists
   with the production default; adding `-C` gives both entry points the same
   flag surface. No spec-level behavior changes (the `authorization`
   capability does not govern CLI flags), so no delta spec for it.

9. **No ADR.** The design rule asks for ADRs on load-bearing environment or
   architecture decisions; none applies here — every existing convention
   (Gentoo-only imports, stderr logging, packaging, secrets) is followed
   unchanged, and the behavior decisions are spec'd in
   `credential-generation` with their rationale recorded above.

10. **Testing stays in `tests/unit/`.** The utility has no Portage or Gentoo
    dependency: config fixtures live in `tmp_path`, TTY checks are injected
    through a fake stdin, and the placeholder-reconciliation test reads the
    committed example. No `tests/integration/` coverage is needed (per the
    project rule, real-Portage coverage belongs there; this change touches
    no Portage).

## Risks / Trade-offs

- [The line matcher misses an unusual `token` formatting] → The matcher
  tolerates whitespace and both quote styles; anything it cannot positively
  locate is refused as an unusable configuration, never guessed; the
  post-write re-parse catches a bad edit before the run reports success.
- [A script rotates the production credential without a prompt
  (non-TTY proceeds)] → Accepted by decision 6: the actor already holds
  root-level write access to the config, which is full control of the
  service; the spec makes the behavior explicit rather than accidental.
- [The placeholder constant drifts from `deployment/config.example.toml`] →
  The reconciliation unit test fails on any divergence.
- [The admin expects the new token to take effect immediately] → The server
  reads its config at startup only; the docs update states the restart step
  (`systemctl restart mcp-gentoo`), as the rotation section already does.
- [Atomic replace changes the file's inode/ownership] → The temp file copies
  the original's mode before `os.replace`; running as root (the normal case)
  preserves root ownership; a non-root run against a root-owned file fails
  on permission and is reported, not worked around.

## Migration Plan

None — the change is additive: a new package, a new console script, a flag
alias, and a docs update. Rollback is removal of the script entry; no state
migrates and no existing behavior changes.