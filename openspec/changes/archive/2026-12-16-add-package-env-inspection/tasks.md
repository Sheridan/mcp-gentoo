# Tasks

## 1. The `envs` field

- [x] 1.1 Extend `portage_env.py` with the per-version env matcher: group the scanned `package.env` records by atom, merge a same-atom record's env names in scan-file order, dedupe keeping order, prepend the `*/*` env names, and match a version's `cp` with `ordered_by_atom_specificity` (compat-gated, trap 33) over a `_pkg_str`; add the env-facts closure and the `VersionInfo` field + version builder in `portage_read.py`; surface it in `package_info.py`'s `_version_payload` and handler docstring, documenting that the USE-flag fields stay the host baseline. Verification: unit tests with fakes cover the pure merge/dedupe core and per-version envs (pinned, bare, category-wildcard, global, cumulative order, empty); the existing `inspect_package` tests stay green.
- [x] 1.2 Update `docs/package-inspection.md` and the api-reference for the `envs` field and the host-baseline USE limitation. Verification: `make doc` builds and the docs describe the field and the limitation.

## 2. Integration and QEMU parity

- [x] 2.1 Add the QEMU parity coverage: on a host carrying pinned, bare, `category/*`, and `*/*` records, the `inspect_package` `envs` for a version equal the env files Portage's own settings apply. Verification: the QEMU integration run completes green on real Portage.

## 3. Prompts and final check

- [x] 3.1 Review and update `tests/prompts/` — the Covers blocks and the prompt text exercising `inspect_package` — for the changed response contract (`envs`). Verification: `tests/unit/test_prompt_coverage.py` passes.
- [x] 3.2 Run `make check`. Verification: `make check` exits 0 — ruff, mypy strict, the unit suite (including prompt coverage), and doctor all pass.

## Workflow follow-up

- Implement after `add-package-env-read` is archived (it extends the adapter's scan). Archive once the review requirements are satisfied; the `change.archive.completed` lifecycle then runs commit-and-push.