# Proposal

## Why

The repository is hosted on GitHub (public) but carries no CI: every commit is
checked only on the Gentoo development host, nothing validates the tree on the
GitHub side, and dependency CVEs are never audited. All the checking tools
already exist as Makefile targets (ruff, mypy strict, unit pytest), and GitHub
Actions, CodeQL, and Dependabot are free and unlimited for public repositories.
Wiring them in means every commit — on every branch — gets remote validation
plus a baseline of free security scanning.

## What Changes

- Add `.github/workflows/ci.yml`: on `push` to any branch and `pull_request`
  (fork coverage), one `check` job that syncs dependencies from the committed
  lock (`uv sync --locked`) and runs `make lint`, `make typecheck`,
  `make audit`. The CI venv is plain — no
  `--system-site-packages`, no Portage — so `make install/check/doctor` stay
  host-only. `make test-unit` joins once the 18 Portage-dependent unit
  tests are fixed (design decision 9; follow-up change).
- Add `.github/workflows/codeql.yml`: CodeQL analysis of the Python sources
  (`build-mode: none`) on the same triggers; findings land in the Security tab.
- Add `.github/dependabot.yml`: weekly update PRs for the `uv` ecosystem
  (`uv.lock`) and the `github-actions` ecosystem.
- Extend `pyproject.toml`: add the ruff `S` (flake8-bandit security) rules to
  `[tool.ruff.lint] select`, ignore `S101` for `tests/**`, add `pip-audit` to
  the dev dependency group; triage any `S` findings in `src/` and `tools/`.
- Add a thin `audit` Makefile target (`uv export` → `pip-audit` over the
  locked tree), deliberately outside `make check` so the host check stays
  network-free.
- Document the pipeline and `make audit` in `DEVELOPMENT.md` (English).
- Out of scope: the QEMU integration tier in CI (GitHub-hosted runners expose
  no KVM; it stays local/on-demand per ADR 0014), branch-protection settings
  (operator GitHub settings, not repository files), secret scanning (already
  automatic for public repositories, zero configuration).

## Capabilities

### New Capabilities

None — pure tooling. This change introduces no spec-level behavior: no MCP
server behaviour, tool, argument, or response contract changes. `.openspec.yaml`
sets `skip_specs: true`, following the `add-github-issue-workflow` precedent.

### Modified Capabilities

None.

## Impact

- **New files**: `.github/workflows/ci.yml`, `.github/workflows/codeql.yml`,
  `.github/dependabot.yml`.
- **Edited**: `pyproject.toml` (ruff `S` + per-file ignores + `pip-audit` dev
  dependency), `Makefile` (new `audit` target), `DEVELOPMENT.md`. `src/` is
  touched only if `S` triage surfaces actionable findings.
- **Conventions**: the Makefile stays the single entry point — `audit` is a
  thin wrapper over uv, with its export file under `trash/` (scratch
  convention). Logging, Portage access, packaging, deployment, and secrets
  conventions are untouched: the workflows use only the built-in
  `GITHUB_TOKEN` (with `security-events: write` for CodeQL) and introduce no
  new secret.
- **Dependencies**: `pip-audit` joins the dev group (new transitive
  dependencies; `uv.lock` updated).
- **Environment constraints verified on the target host, not assumed**:
  - Repository `Sheridan/mcp-gentoo` is public (`gh repo view`: visibility
    PUBLIC) → Actions, CodeQL, and secret scanning are free and unlimited.
  - `gh` is authenticated as `Sheridan` with `repo` scope.
  - uv 0.13.13; `uv export --format requirements.txt` exists (verified via
    `uv export --help`) — the pip-audit input path.
  - mypy's `ignore_missing_imports` override for `portage.*` allows strict
    type-checking without system Portage. The unit tests' Portage
    independence — claimed via the Makefile and the openspec design rules —
    turned out false for 18 tests during apply (they transitively import
    the system `portage`); they stay host-side until fixed (design
    decision 9).
  - GitHub-hosted Linux runners expose no KVM (documented platform
    constraint) → the QEMU tier cannot run in CI.
  - The code-scanning alerts endpoint currently answers 404 "no analysis
    found" (no prior CodeQL analysis; this change enables it).
- **Bootstrap**: the archive lifecycle (`commit-and-push`) pushes this change
  to `master`; that push is the first real run of the new pipeline — the
  change verifies itself.
- **Risk**: ruff `S` may raise false positives (triage lands narrow per-file
  ignores); the `audit` step needs network (PyPI/OSV) and can fail on
  outages — a visible, retryable signal, not a silent one.
- **No MCP tool** is added, renamed, or removed, so the prompt-coverage and
  README tools-section rules do not apply.