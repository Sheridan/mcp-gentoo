# Design

## Context

See proposal.md — Why. Current state that shapes the approach:

- The repo works directly on `master`; all 40+ archived changes landed there
  (precedent: `add-github-issue-workflow` proposal).
- The Makefile is the single entry point and holds no build logic; `lint`,
  `typecheck`, `test-unit` are thin `uv run` wrappers. `install`/`check`/
  `doctor` require system Portage (ADR 0001) and cannot run on a GitHub
  runner.
- The unit suite is meant to be Gentoo/Portage-independent (openspec
  config, design rules), and mypy carries `ignore_missing_imports` for
  `portage.*`, so strict type-checking works without Portage installed —
  but applying this change falsified the first half: 18 unit tests (14 in
  `test_package_build_diagnostics.py`, 1 in `test_package_install.py`, 3
  in `test_portage_read.py`) transitively reach
  `portage_read.is_valid_atom`'s lazy `from portage.dep import Atom` and
  fail on a Portage-less machine. Verified by running the suite with
  `import portage` blocked: 18 of 2584 fail, all through that one import;
  the fix pattern already exists in the suite
  (`_install_fake_portage_dep` injects a fake `portage.dep.Atom` through
  `sys.modules`). Landing the fix is a follow-up change (decision 9).
- The integration suite runs in a QEMU VM (ADR 0014); GitHub-hosted Linux
  runners expose no KVM.
- ruff already enforces a deliberately narrow, commented rule set
  (E4/E7/E9/F/I/UP/T20) with a narrow per-file exemption for `tools/**`.
- Tool caches and scratch live under `trash/` (gitignored).

## Goals / Non-Goals

**Goals:**

- Every commit on every branch is validated remotely: lint (+format), strict
  types, dependency CVE audit. The unit-test tier joins as soon as the 18
  Portage-dependent tests are fixed (decision 9).
- Free security baseline: ruff `S` rules, pip-audit, CodeQL, Dependabot.
- CI mirrors the local checks exactly — same make targets, same tools, same
  config; no CI-only behavior that locals cannot reproduce. The one
  exception is the deferred unit-test tier (decision 9).
- Zero new secrets; only the built-in `GITHUB_TOKEN`.

**Non-Goals:**

- QEMU integration tier in CI (stays host/on-demand per ADR 0014).
- Unit-test tier in CI in v1 — 18 tests still import the system Portage
  (decision 9; follow-up change).
- Branch protection rules (operator GitHub settings, not repo files).
- Auto-merge of Dependabot PRs; version grouping policies.
- Nightly/scheduled runs (per-commit only in v1; CodeQL schedule optional).
- `make doc` (mkdocs --strict) in CI — cheap to add later, out of v1 scope.

## Decisions

1. **Triggers: `push` (all branches) + `pull_request`.** The operator asked
   for "every commit, any branch". `pull_request` is added because fork PRs
   never fire `push`. Concurrency group per ref with `cancel-in-progress`
   suppresses rapid-fire pushes on the same branch. Duplicate runs for
   same-repo PR branches (push ref vs pull ref) are accepted — free on a
   public repo. *Alternative:* push-main+PR (standard, less noise) —
   rejected by the operator; *PR-only* — rejected because the repo commits
   directly to `master`.

2. **CI builds a plain venv via `uv sync --locked`, then runs make targets.**
   Runners have no Gentoo/Portage, so `make install` (which owns the
   `--system-site-packages` flag and the `check_env` preflight) cannot be
   used; `uv sync --locked` recreates the environment from the committed lock
   and *fails when the lock is stale* — exactly the drift CI should catch.
   *Alternative:* `--frozen` (uses the lock as-is without checking freshness)
   — rejected: hides the drift.

3. **No QEMU tier in CI.** GitHub-hosted Linux runners expose no KVM
   (documented platform constraint), and ADR 0014's environment needs it.
   Integration stays `make qemu_test` on the host. *Alternative:* self-hosted
   runner with nested virtualization — rejected for v1 (ops burden); a
   nightly tier on self-hosted hardware is a possible future change. This is
   a load-bearing environment decision → short ADR `0034` (test tiers' place
   in CI), per the config rule.

4. **Security lint via ruff `S` rules, not bandit.** One tool, one config,
   identical local and CI behavior (`make lint` picks `S` up automatically);
   no new lint dependency or second exclusion system. `tests/**` gets an
   `S101` ignore (assert is the test idiom). Triage: true positives in
   `src/`/`tools/` are fixed; false positives get narrow per-file ignores,
   following the existing `tools/** = ["T20"]` precedent. *Alternative:*
   separate `bandit` step CI-only — rejected: diverges from the local cycle
   and adds a second config surface.

5. **pip-audit as a dev dependency behind a thin `make audit` target.**
   `uv export --format requirements.txt` (verified present in uv 0.13.13)
   exports the locked tree — the input pip-audit understands; dev group
   included, because dev dependencies carry CVEs too. The export file lands
   under `trash/` (scratch convention). Keeping it in the dev group +
   Makefile makes the CI check locally reproducible, honoring the
   single-entry-point convention. The target is deliberately *not* part of
   `make check`: the host check stays network-free. *Alternative:* CI-only
   `uvx pip-audit` — rejected: not reproducible locally, CI diverges from
   the Makefile.

6. **Dependabot with `package-ecosystem: "uv"`, weekly.** Verified: the
   `pip` ecosystem does not parse `uv.lock` correctly (known CVE blind spot;
   Astral docs and dependabot-core issues), so `uv` is the only correct
   ecosystem here. A second entry maintains `github-actions` majors so the
   workflow pins stay current. *Alternative:* Renovate — capable but another
   bot and config surface; Dependabot is native and free.

7. **CodeQL: `init` with `languages: python`, `build-mode: none`, then
   `analyze`.** Python is interpreted; there is no build step to codify.
   Free and unlimited while the repo is public (verified: visibility PUBLIC).
   *Alternative:* CodeQL default setup (auto-detection) — manual init kept
   because it is explicit for a single-language repo.

8. **One `check` job with named steps, not parallel jobs.** A single cached
   uv setup serves all steps; step names give failure attribution.
   *Alternative:* parallel lint/typecheck/test/audit jobs — rejected: four
   cold venv setups and more YAML for a repo whose steps take seconds.

9. **The unit-test tier stays out of CI in v1** (operator decision during
   apply). The openspec rule requires unit tests to be Portage-independent,
   but 18 of them transitively import the system `portage` through
   `portage_read.is_valid_atom`'s lazy `from portage.dep import Atom`
   (verified: running the suite with the import blocked fails 18 of 2584,
   all through that one import — see Context). A CI runner has no Portage,
   so `make test-unit` would be red on the very first run. Rather than
   shipping a knowingly-red pipeline or absorbing a test-suite refactor
   into this change, the operator chose to ship CI without the unit-test
   step. Follow-up: inject the suite's existing fake-portage pattern
   (`_install_fake_portage_dep`, via `sys.modules`) into the 18 tests,
   then add `make test-unit` back — a one-line workflow change.
   *Alternative:* fix the 18 tests within this change — rejected by the
   operator (scope); *ship red and triage later* — rejected: a red
   pipeline on day one trains people to ignore it.

## Risks / Trade-offs

- [ruff `S` false positives] → triage task fixes true positives and lands
  narrow per-file ignores; the rule set stays auditable.
- [CI does not run the unit tier] → `make check` on the host remains the
  full gate; the gap closes with decision 9's follow-up. Until then CI
  covers lint, strict types, and dependency CVEs only.
- [`audit` step depends on PyPI/OSV availability] → failure is visible and
  rerunnable; a cached advisory DB was rejected as overkill for v1.
- [`uv sync --locked` fails on a forgotten lock update] → by design; the fix
  is `uv lock` + commit, and the failure message says so.
- [Duplicate CI runs on same-repo PR branches] → accepted; free on public
  repos; concurrency cancels same-ref supersessions.
- [CodeQL initial findings noise] → triage via the Security tab; alerts are
  dismissable with reasons. First-run noise is expected, not a defect.
- [Free-tier guarantees assume public visibility] → if the repo ever goes
  private, Actions minutes become capped and CodeQL needs GHAS; revisit on
  any visibility change.

## Migration Plan

No runtime migration — the change is additive. Landing order: `pyproject.toml`
+ `Makefile` first (S triage and `make audit` green locally), then workflow
files, then docs. The archive lifecycle pushes to `master`, and that push is
the first real run of the pipeline: the change verifies itself. Rollback is a
plain revert; nothing in the repo depends on the workflows yet.

## Open Questions

- Exact action major versions (`actions/checkout`, `astral-sh/setup-uv`,
  `github/codeql-action`) — pin current majors during implementation;
  Dependabot's `github-actions` entry maintains them afterwards.
- Whether to add a weekly CodeQL `schedule:` trigger or a `make doc` step
  later — both are cheap additions that do not change this approach.