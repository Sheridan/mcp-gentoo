# Proposal

## Why

`inspect_package` reports what the tree and the installed database know about a
package, but not which per-package env files apply to a version — a client has to
cross-reference `package.env` by hand to learn that `dev-python/numpy` builds
under `lto.conf` and `no-march-native.conf`. This change adds a per-version
`envs` field: the env files that apply to each version, in the cumulative order
Portage applies them, so a client can see a package's build tuning in the same
call as its keywords and USE flags.

**Depends on:** `add-package-env-read` (the `portage_env.py` scan of
`package.env` and the `config_files` machinery this field reads through). Archive
and implement it first.

## What Changes

- Modify `package-inspection`: every version in `inspect_package`'s result gains
  an `envs` field — the env names of every `package.env` record matching that
  version, in cumulative application order, matched as Portage itself matches
  configuration atoms to versions (version-pinned, bare, `category/*`, `*/*`). A
  version no env applies to reports an empty list.
- The `envs` field is computed by the adapter scanning `package.env` (grouping
  and merging records the way `grabdict_package` does), matching a version's `cp`
  with `ordered_by_atom_specificity` (compat-gated, trap 33), deduping, and
  prepending the `*/*` env names. The `enabled_use_flags` / `disabled_use_flags`
  fields stay the host baseline — per-package USE resolution from env or
  `package.use` is explicitly out of scope and documented as a limitation.

This change introduces spec-level behavior (a new response field). It is not pure
tooling.

## Capabilities

### New Capabilities

(none.)

### Modified Capabilities

- `package-inspection`: a new per-version `envs` field on `inspect_package`. The
  version entry's other fields, including the host-baseline USE flags, are
  unchanged.

## Impact

- **Code**: `src/mcp_gentoo/portage_read.py` (`VersionInfo` + the version
  builder, fed by an injected env-facts closure), `src/mcp_gentoo/package_info.py`
  (`_version_payload` + handler docstring). The env scan/match lives in
  `portage_env.py` (from `add-package-env-read`), extended with the per-version
  matcher.
- **Portage access**: the matcher reuses `ordered_by_atom_specificity` and
  `_pkg_str` under `_PORTAGE_LOCK`, the same compat-gated pattern
  `keyword_facts_for_version` uses (trap 33, ADR 0023).
- **Conventions**: logging, ruff T20, mypy strict; unit tests independent of
  Gentoo (the pure merge/dedupe core with fakes), real-Portage parity in
  `tests/integration` under QEMU.
- **Docs**: `docs/package-inspection.md` and the api-reference for the `envs`
  field and the host-baseline USE limitation.
- **Tests**: `tests/prompts/` review task (the `inspect_package` response
  contract changes), verified by `tests/unit/test_prompt_coverage.py`.