# Tasks

## 1. License-tool guards (`package_licenses.py`)

- [x] 1.1 Apply `@guard_during_sync` to the four license read handlers (`handle_list_licenses`, `handle_list_license_groups`, `handle_show_license`, `handle_show_license_group`), mirroring the decorator usage in `news.py`. Verification: new tests in `tests/unit/test_sync_guard.py` — each handler refuses with the `sync_in_progress` payload under the `sync_env` fake sync and passes through when idle; `uv run pytest tests/unit/test_sync_guard.py` passes.
- [x] 1.2 Insert a `sync_state.guard_response()` check immediately after the session gate in the shared `_write_license` pipeline — one insert covers all four write tools. Verification: new unit tests — a write inside a session under a fake sync refuses with `sync_in_progress` and leaves the configuration untouched; a sessionless call under a fake sync still reports `no_active_session` (the gate order holds); `uv run pytest tests/unit` passes.
- [x] 1.3 Update `docs/package-license.md`: document the `sync_in_progress` refusal for the eight tree-reading or tree-validating tools and the `list_configured_licenses` exception (configuration-only, remains callable during a sync). Verification: `make doc` builds `--strict`.

## 2. Profile-switch guard (`profiles.py`)

- [x] 2.1 Insert a `sync_state.guard_response()` check immediately after the session gate in `handle_set_profile`, before `_switch` runs or `eselect profile set` is spawned. Verification: new unit tests — the switch inside a session under a fake sync refuses with `sync_in_progress`, the selected profile is unchanged, and the `_spawn` seam is never called; without a session, `no_active_session` still takes precedence; `uv run pytest tests/unit` passes.
- [x] 2.2 Rewrite the `docs/profiles.md` paragraph claiming "the switch is not guarded during synchronization" with the validation-reads rationale: the target validation reads `profiles/profiles.desc`, the profile directory's existence, and the `deprecated` marker — tree content a sync modifies. Verification: `make doc` builds and no docs page claims the switch is unguarded during a sync.

## 3. Convention clarification (docs)

- [x] 3.1 Mirror the `query-conventions` delta in `docs/query-conventions.md`'s Sync guard section: reading the tree to validate a call's input counts as reading it — a configuration-targeted write validated against tree data refuses during a sync; configuration-only tools remain callable. Verification: manual review — the section matches the spec delta's wording.

## 4. Prompts and final checks

- [x] 4.1 Review and update `tests/prompts/groups/package-license.md` and `tests/prompts/groups/profiles.md`: the nine tools' response contracts gain a possible `sync_in_progress` status, so the Covers blocks and prompt text may be stale. Verification: `uv run pytest tests/unit/test_prompt_coverage.py` passes. Review outcome: no text changes needed — neither prompt describes sync behavior for its tools, the Covers blocks are unchanged (no tool renames), and the mid-sync refusal convention is exercised centrally in the repositories group's scenario 5.
- [x] 4.2 Add real-Portage integration coverage in `tests/integration`: under a running synchronization — via the `MCP_GENTOO_SYNC_PID_FILE` isolation seam or a live sync — the eight license tools and the profile switch refuse with `sync_in_progress`, and `list_configured_licenses` proceeds. Verification: `make qemu_test` passes with the new integration tests.
- [x] 4.3 Full gate: `make check` (install, lint, typecheck, test-unit, doctor) and `openspec validate "close-sync-guard-gaps" --strict`. Verification: both commands exit 0.

## Workflow follow-up

- When archiving, sync the delta specs (`package-license`, `profiles`, `query-conventions`) into `openspec/specs/`.
- Archive the change once the review requirements are satisfied; the `change.archive.completed` lifecycle action commits and pushes the result.