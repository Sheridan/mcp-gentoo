# Tasks

## 1. Foundation

- [x] 1.1 `docs/adr/0028-package-env-write-boundary.md` — the single-writer and scoped guarded orphan-deletion commitments. Verification: `make doc` builds and the ADR follows the 0017/0027 structure. (Landed during the spike phase.)

## 2. Write engine (`portage_env.py`)

- [x] 2.1 Implement the `add_package_env` engine in `portage_env.py`: the call-level refusals (empty packages, empty envs), per-atom judgement (wildcard → `category_wildcard_unsupported`, invalid / USE-bracket → `invalid_atom`, via the shared `judge_input_atom` and the read change's validator), env-name validation (whitespace / absolute / `..` refused), append-and-dedupe onto an atom's existing record, missing env-file creation (parents included) with a "created, needs configuring" report, and one-record-per-atom consolidation with `consolidated_from`. Verification: unit tests with a fake validator and an `MCP_GENTOO_PORTAGE_CONFIG_ROOT` tmp root cover add (new, append, already_present), missing-file creation, env-name refusals, and each gate; the suite stays Portage-independent.
- [x] 2.2 Implement the `remove_package_env` engine: detach the named envs or all when omitted, remove an emptied record, and the scoped guarded orphan-env-file deletion (this call's orphans only, counting every record including hand-written wildcards, regular files under `/etc/portage/env`, no symlink escape, reported by path). Verification: unit tests cover detach (named and omitted), emptied-record removal, and orphan deletion scope and guards (still-referenced kept, pre-existing orphan untouched, symlink escape refused).
- [x] 2.3 Wire the single-file→directory migration and the atomic writes through `config_files` under `_PORTAGE_LOCK`, including `migration_blocked_by_wildcards`. Verification: unit tests cover the migration, the wildcard block, and the failed-migration rollback; the integration run never touches the real `/etc/portage`.

## 3. Handler and capability docs

- [x] 3.1 Extend the `package_env.py` handler from `add-package-env-read`: the `add_package_env` and `remove_package_env` tool schemas with docstrings carrying the atom grammar, env-name rule, and status vocabulary, result shaping into the family `status`/`reason`/`applied`/`rejected` contract with English-instruction reasons, session-journal recording (`no_active_session` refusal), and registration in `server.py`. Verification: unit tests confirm both tools register, shape results per the specs, and journal writes; the server tool list includes them.
- [x] 3.2 Extend `docs/package-env.md` with the two write tools and their status vocabulary. Verification: `make doc` builds and the page documents each write tool.

## 4. Integration and QEMU coverage

- [x] 4.1 Add `tests/integration` coverage for the write tools against an isolated config root: add (append/dedupe/create-missing-file/consolidation), remove (detach/empty-record/orphan deletion), migration, and the gates, on real Portage. Verification: the integration tests pass against a tmp root, never the real `/etc/portage`.
- [x] 4.2 Provision the QEMU fixtures (a directory-form and a single-file `package.env` carrying a wildcard line; env files present, missing, and orphaned) and add the QEMU scenarios for the migration block, the scoped orphan deletion, and the created-then-configured env file. Verification: the QEMU integration run completes green on real Portage.

## 5. Prompts, README, and final check

- [x] 5.1 Review and update `tests/prompts/` — the Covers blocks and the prompt text — for the two new write tools. Verification: `tests/unit/test_prompt_coverage.py` passes.
- [x] 5.2 Regenerate the README tools section between the `tools:start`/`tools:end` markers: add `add_package_env` and `remove_package_env` to the `package-env` block. Verification: manual review that the section equals `build_server(...).list_tools()` and every module links to its docs page.
- [x] 5.3 Run `make check`. Verification: `make check` exits 0 — ruff, mypy strict, the unit suite (including prompt coverage), and doctor all pass.

## Workflow follow-up

- Implement after `add-package-env-read` is archived (it extends the capability, adapter, handler, and boundary that change creates). Archive once the review requirements are satisfied; the `change.archive.completed` lifecycle then runs commit-and-push.