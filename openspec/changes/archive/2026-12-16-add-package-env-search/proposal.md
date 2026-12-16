# Proposal

## Why

`search_packages` finds packages in the tree, the installed database, or the
orphans, but there is no way to search the host's per-package environment
configuration — which atoms are mapped to which env files — from the search tool.
A client that wants "which env records mention `numpy`" or "which atoms use an
env whose name matches `lto`" has to read `package.env` by hand. This change adds
`scope='env'`: a regex search over the configured `package.env` records.

**Depends on:** `add-package-env-read` (the `portage_env.py` scan of
`package.env` this scope reads through). Archive and implement it first.

## What Changes

- Modify `package-search`: a new plain `scope='env'` value. It matches the
  optional pattern against a record's atom **or** its env names and reports the
  configured records — the atom as written and its env names — paginated per
  query-conventions. It searches the configuration, not the package tree: a
  wildcard record the host carries is reported like any other, and atoms are not
  resolved into tree packages (wildcard resolution is heavy and ambiguous, and the
  configured record is the honest unit).
- The `scope` enumeration and the `invalid_scope` `valid_scopes` list gain `env`
  (four plain values). The existing tree/installed/orphans/set scopes are
  unchanged.

This change introduces spec-level behavior (a new search scope). It is not pure
tooling.

## Capabilities

### New Capabilities

(none.)

### Modified Capabilities

- `package-search`: a new `scope='env'` value — search the configured
  `package.env` records by regex over the atom or the env name. The scope
  enumeration and the `invalid_scope` `valid_scopes` list gain `env`; the existing
  scopes are unchanged.

## Impact

- **Code**: `src/mcp_gentoo/package_search.py` (the env scope), reading the
  `package.env` records through `portage_env.py` (from `add-package-env-read`).
- **Portage access**: none new — `scope='env'` reads configuration files through
  the `config_files` scan; it touches no package database and holds no tree lock.
- **Conventions**: logging, ruff T20, mypy strict; unit tests independent of
  Gentoo (fakes over a tmp config root).
- **Docs**: `docs/package-search.md` and the api-reference for `scope='env'`.
- **Tests**: `tests/prompts/` review task (the `search_packages` scope argument
  changes), verified by `tests/unit/test_prompt_coverage.py`. No README tools
  regeneration — the change adds no tool, only a scope value.