# Tasks

## 1. Security lint (ruff S)

- [x] 1.1 Add `"S"` to `[tool.ruff.lint] select` in `pyproject.toml` and add
  `"tests/**" = ["S101"]` to per-file-ignores (assert is the test idiom);
  verification: `uv run ruff check .` runs with the S rules enabled — exit 0
  or reports only the findings triaged in 1.2.
- [x] 1.2 Triage the S findings: fix true positives in `src/` and `tools/`;
  add narrow per-file ignores only with a justification comment, following the
  existing `tools/** = ["T20"]` precedent; verification: `make lint` and
  `make typecheck` both exit 0.

## 2. Dependency audit

- [x] 2.1 Add `pip-audit` to `[dependency-groups] dev` in `pyproject.toml`
  and run `uv sync`; verification: `uv.lock` is updated and
  `uv run pip-audit --version` prints a version.
- [x] 2.2 Add the thin `audit` Makefile target: export the locked tree with
  `uv export --format requirements.txt` into `trash/` (exact flags confirmed
  against `uv export --help` during implementation), then run
  `uv run pip-audit -r <export>`; update `.PHONY` and the header comment;
  verification: `make audit` runs end to end — expected exit 0 with the
  current lock, or reported advisories are fixed/justified before moving on;
  `make clean` still sweeps the export file (trash convention).
- [x] 2.3 Document `make audit` in `DEVELOPMENT.md` (English): development
  cycle table entry plus a one-line description; verification: manual review
  that the documented command matches the Makefile exactly, and `make doc`
  stays green.

## 3. GitHub workflows

- [x] 3.1 Add `.github/workflows/ci.yml`: `push` (all branches) +
  `pull_request`, concurrency group per ref with `cancel-in-progress`,
  `permissions: contents: read`, one `check` job on `ubuntu-latest` —
  checkout, `astral-sh/setup-uv` with `enable-cache`, `uv sync --locked`,
  `make lint`, `make typecheck`, `make audit`; pin current action majors.
  `make test-unit` is deliberately absent — operator decision during apply,
  design decision 9: 18 unit tests still import the system Portage; the
  follow-up change adds the step back. verification: the YAML parses (e.g.
  `yaml.safe_load`), and the steps match design decisions 2, 8, and 9.
- [x] 3.2 Add `.github/workflows/codeql.yml`: same triggers,
  `permissions: security-events: write` + `contents: read`,
  `github/codeql-action/init` with `languages: python` and `build-mode: none`,
  then `github/codeql-action/analyze`; verification: the YAML parses.
- [x] 3.3 Add `.github/dependabot.yml`: weekly `package-ecosystem: "uv"`
  (directory `/`) and `package-ecosystem: "github-actions"`; verification:
  the YAML parses and the ecosystem values match design decision 6
  (`"uv"`, never `"pip"`).
- [x] 3.4 Write ADR `docs/adr/0034-ci-test-tier-placement.md` (short,
  numbered, English): per-commit CI runs static checks and the dependency
  audit only; both test tiers stay host-side in v1 — the QEMU integration
  tier because GitHub-hosted runners expose no KVM (ADR 0014), the unit
  tier because 18 tests still import the system Portage (design decision
  9, with the path back in); add its entry to the `mkdocs.yml` ADR nav;
  verification: `make doc` (--strict) is green and the ADR appears in the
  site nav.
- [x] 3.5 Document the pipeline in `DEVELOPMENT.md` (English): triggers, what
  the `check` job runs, and what deliberately does not run in CI
  (`install`/`check`/`doctor` need system Portage; the QEMU tier needs KVM;
  the unit tier is deferred per design decision 9); verification: manual
  review against the actual workflow files, and `make doc` stays green.

## 4. Integration check

- [x] 4.1 Full local gate after all groups land: `make check` (install, lint,
  typecheck, test-unit, doctor) and `make audit`; verification: both exit 0
  and `git status` shows only the intended files.

## Workflow follow-up

- Archive the change once groups 1–4 are green; the `commit-and-push`
  lifecycle commits the archived change and pushes `master` — that push is
  the first real run of the new pipeline.
- After the push: confirm via `gh run list` that the CI run and the CodeQL
  run appear for the commit and turn green; confirm the repository's
  Dependabot settings list both ecosystems.
- If the first run is red, triage the failure manually (or via the future
  `github-feedback` skill from the add-github-feedback-skill change).
- Follow-up change (separate from this one): fix the 18 Portage-dependent
  unit tests — inject the suite's existing fake-portage pattern into the
  tests that reach `portage_read.is_valid_atom` — then add `make test-unit`
  back to the CI check job (design decision 9).