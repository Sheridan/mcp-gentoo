# Proposal

## Why

The read side (`add-package-env-read`) lets a client see the host's per-package
environment overrides; this change lets a client change them. `add_package_env`
maps package atoms to env files in `/etc/portage/package.env` — creating a
referenced env file when it is missing — and `remove_package_env` withdraws that
mapping, deleting an env file the removal orphans. Without these, managing
per-package build tuning still means hand-editing two files, and an LLM client
cannot assign, append, or withdraw an env through the server.

**Depends on:** `add-package-env-read` (it creates the `package-env` capability,
the `portage_env.py` adapter, and the boundary this change extends). Archive and
implement it first.

## What Changes

- Modify the `package-env` capability with two write tools:
  - `add_package_env(packages, envs)` — assign env file(s) to package atom(s);
    new env names append to an atom's existing list and dedupe
    (`already_present`); a named env file that does not exist is created empty
    (parents included) and the result reports it needs configuring; one
    record per atom is consolidated; the single-file `package.env` migrates on
    first write.
  - `remove_package_env(packages, envs=None)` — detach the named env(s) from
    each atom, or from every env when `envs` is omitted; an atom whose env list
    empties has its record removed; an env file this call leaves unreferenced —
    counting every record including hand-written wildcards — is deleted, scoped
    to regular files under `/etc/portage/env` with no symlink escape and reported.
- The write tools refuse `cat/*` and `*/*` atoms (`category_wildcard_unsupported`)
  and USE-bracket atoms (`invalid_atom`, per the read change's validator), validate
  env names for filesystem safety, and record every mutation in the session
  journal (`no_active_session` refusal without one).
- Extend `portage_env.py` with the write engine and `package_env.py` with the two
  tool handlers; both stay inside the ADR 0028 boundary the read change sanctioned.

This change introduces spec-level behavior (new write tools). It is not pure
tooling.

## Capabilities

### New Capabilities

(none — this change modifies `package-env`, created by `add-package-env-read`.)

### Modified Capabilities

- `package-env`: adds the write requirements — assigning and withdrawing env
  mappings, missing-env-file creation, scoped guarded orphan deletion, the
  wildcard / USE-bracket / env-name / empty-parameter refusals, one-record
  consolidation, single-file migration, and the session-journal commitment. The
  read requirements from `add-package-env-read` are unchanged.

## Impact

- **Code**: `src/mcp_gentoo/portage_env.py` (write engine — the adapter the read
  change created), `src/mcp_gentoo/package_env.py` (the two write-tool handlers).
- **Portage access**: writes go through the shared `config_files.py` plan and the
  atomic tempfile + `os.replace` writer under the ADR 0028 boundary; the
  validator is the read change's loader-grammar-less-USE binding. Orphan deletion
  is the first config-family file deletion, confined and reported.
- **Conventions**: logging through the project's stderr setup; ruff T20; mypy
  strict; unit tests independent of Gentoo (fakes), integration tests with real
  Portage under an isolated config root.
- **Docs**: `docs/package-env.md` grows the two write tools; the README tools
  section between the `tools:start`/`tools:end` markers.
- **ADR**: `docs/adr/0028-package-env-write-boundary.md` (landed during the spike
  phase) records the single-writer and scoped-deletion commitments this change
  implements.
- **Tests**: `tests/prompts/` review task (new tools change the prompt surface),
  verified by `tests/unit/test_prompt_coverage.py`; README tools-section
  regeneration; QEMU parity for orphan deletion and migration.