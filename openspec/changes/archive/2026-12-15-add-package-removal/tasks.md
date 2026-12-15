# Tasks

## 1. Host verification (spikes before resolution and parser code)

- [x] 1.1 Identify the Portage 3.x entry point — through the typed facade (`portage_read` or a new adapter function) — that reveals the selected/active slot of a package installed in several slots, and probe it on the QEMU test host. Verification: a probe over a real multi-slot package prints the active slot; if no entry point exists, stop and escalate per design decision 7 instead of shipping a silent fallback; findings recorded in the adapter module docstring.
- [x] 1.2 Capture `emerge --unmerge` behavior on the QEMU host: the start/completion output markers, the locked-database failure text, and exactly which file classes survive an unmerge (runtime files, config backups, generated data). Verification: the markers and surviving-file classes are stored as unit-test fixtures and the fixture-parsing tests pass.

## 2. Removal contract and run model

- [x] 2.1 Write ADR 0025 in `docs/adr/` (short, numbered, English): the two-phase removal contract — check-first gate, journal snapshot, operator-approval gates. Verification: `make doc` builds with the ADR listed, and `design.md` references it.
- [x] 2.2 Add `RunKind.UNINSTALL` to `install_state.py` — slot claim, pid file, orphan detection, and busy payloads unchanged except the kind. Verification: unit tests on temp pid paths claim and release an uninstall run, and a busy payload names the holding kind; the existing install-state tests still pass.
- [x] 2.3 Extend `install_runner.py` with the unmerge argv mapping: `emerge --unmerge` plus the concrete atoms, keeping the `--color=n --keep-going=n` invariants, never `--jobs` or `--ignore-default-opts`, no news snapshot, no pretend. Verification: `build_command` unit tests against frozen expected argv for each target shape.
- [x] 2.4 Add unmerge marker parsing with the minimal failure classes (`lock`, `unknown`) from the task 1.2 fixtures; unrecognized markers surface raw, never dropped. Verification: unit tests parse the recorded fixtures — a completed run yields the unmerged list, lock output classifies as `lock`, unrecognized output falls back to `unknown`.
- [x] 2.5 Wire the journal deferred record and finalization for uninstall runs, mirroring the install run's mechanism: recorded `finished=false` at start, finalized exactly once with the outcome. Verification: unit tests on a temp journal — start writes the unfinished entry, the completion observation finalizes it, a second observation changes nothing.

## 3. The check tool

- [x] 3.1 Implement the `uninstall_packages_check` handler in a new `package_uninstall.py`: mode validation (exactly one of `atoms`, `set`, `orphans`, else `invalid_target`), the session gate (`no_active_session`), and the sync guard (`sync_in_progress`). Verification: unit tests for each refusal with the expected status and reason payload.
- [x] 3.2 Implement target resolution: atoms to every installed version and slot with the active-slot mark (task 1.1's API through the typed facade), `not_installed` for no match, `invalid_atom` per the query grammar; the user-set mode with `invalid_set`/`system_set` refusals and membership expansion; the orphan scope reusing `portage_read`'s orphan definition (orphan versions only for mixed packages). Verification: unit tests over fake vdb/tree fixtures covering multi-slot marking, a partially orphan package, and the set refusals.
- [x] 3.3 Add the risk flags: `system`-set membership and reverse dependencies of still-installed packages (via the existing dependency data), flagged and never refused. Verification: unit tests — a system member is flagged, a depended-on orphan is flagged, an ordinary target carries no flag.
- [x] 3.4 Implement the snapshot and journal recording: the full per-package file lists (vdb CONTENTS plus runtime files via the `portage_files` adapter) recorded uncapped per the session-history delta, and the paginated tool response (offset, limit default 512, total, deterministic sort, per-entry summary with file count, size, and flags). Verification: unit tests assert the journal file carries the full snapshot while the response page is capped, and a refused check records nothing.

## 4. The uninstall tool, the status tool, registration

- [x] 4.1 Implement the `uninstall_packages` handler: `invalid_atom` validation, the `check_required` coverage gate (union of the session's check records), `not_installed` target revalidation, `system_set_protected` unless `allow_system_removal` is true, and the guard order session → sync → slot with no jobs gate. Verification: unit tests for every refusal code and the happy start; a slot-busy refusal names the holding kind.
- [x] 4.2 Implement the `uninstall_status` handler: `idle`, `running`, `completed` with the unmerged list, `failed` with reason and `lock`/`unknown` class, `cancelled`, `orphaned` with the pid; the leftover diff of the journal snapshot against the disk, cached in the run record, paginated with counts and the operator-confirmation reason; strictly read-only. Verification: unit tests per state plus a leftover diff over temp journal and temp-tree fixtures — surviving files reported, a fully cleaned package reports zero.
- [x] 4.3 Register the three tools with annotations and docstring contracts: check `read_only_hint=True` (description states the journal recording), uninstall `destructive_hint=True` with the operator-command wording for `allow_system_removal`, status `read_only_hint=True`; descriptions direct uninstall polling to `uninstall_status` and leftover cleanup to `delete_path` after operator confirmation. Verification: registration unit tests, and `build_server(...).list_tools()` includes `uninstall_packages_check`, `uninstall_packages`, and `uninstall_status` with the expected annotations.

## 5. Docs and catalogs

- [x] 5.1 Add the docs page for the package-removal capability (response shapes, guard order, refusal vocabulary, operator gates) and wire it into the mkdocs nav. Verification: `make doc` succeeds and the page appears in the nav.
- [x] 5.2 Review and update `tests/prompts/`: the Covers blocks and the prompt text exercising the three new tools, including the operator confirmations for system removal and for leftover deletion. Verification: `tests/unit/test_prompt_coverage.py` passes.
- [x] 5.3 Regenerate the README tools section between the `tools:start`/`tools:end` markers (domain grouping, module tables, docs links, first-sentence summaries). Verification: manual review that the section equals `build_server(...).list_tools()` and every module links to its docs page.

## 6. Integration and final checks

- [x] 6.1 Add the real-Portage integration flow in `tests/integration`: install a small package, run the check, uninstall it, and assert the status carries the unmerged package and the leftover report. Verification: `pytest tests/integration` passes on the test host.
- [x] 6.2 Full gate: `make check` (install, lint, typecheck, test-unit, doctor) and `openspec validate "add-package-removal" --strict`. Verification: both commands exit 0.

## Workflow follow-up

- When archiving, sync the delta specs into `openspec/specs/` and align the session-history Purpose wording ("every successful host mutation") with the extended recording duty.
- Archive the change once the review requirements are satisfied; the `change.archive.completed` lifecycle action commits and pushes the result.