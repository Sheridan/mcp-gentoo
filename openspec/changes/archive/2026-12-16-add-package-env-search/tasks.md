# Tasks

## 1. The `env` scope

- [x] 1.1 Add `scope='env'` to `search_packages` in `package_search.py`: a plain scope matching the optional pattern against the configured `package.env` records (atom or env name) through the `portage_env` scan, reporting the records (atom as written + env names), paginated and ordered per query-conventions, with `invalid_pattern`, empty-is-success, the `scope` echo, and `valid_scopes` naming the four plain values (`tree`, `installed`, `orphans`, `env`). Verification: unit tests cover env-scope selection, atom match, env-name match, omitted pattern, a reported wildcard record, invalid pattern, pagination, and an empty result; the existing scope tests stay green.
- [x] 1.2 Update `docs/package-search.md` and the api-reference for `scope='env'`. Verification: `make doc` builds and the docs describe the scope.

## 2. Prompts and final check

- [x] 2.1 Review and update `tests/prompts/` — the Covers blocks and the prompt text exercising `search_packages` — for the changed `scope` argument. Verification: `tests/unit/test_prompt_coverage.py` passes.
- [x] 2.2 Run `make check`. Verification: `make check` exits 0 — ruff, mypy strict, the unit suite (including prompt coverage), and doctor all pass.

## Workflow follow-up

- No README tools regeneration — the change adds no tool, only a scope value. Implement after `add-package-env-read` is archived (it reads the adapter's scan). Archive once the review requirements are satisfied; the `change.archive.completed` lifecycle then runs commit-and-push.