# Tasks

## 1. Stand research and errata evidence (QEMU)

- [x] 1.1 Recreate config-conflict scenarios on the QEMU stand with a throwaway
  overlay (the `mcgtest` pattern): a package installing an `/etc` config, the config
  modified by hand, then remerged — covering multiple pending versions
  (`._cfg0000_`/`._cfg0001_` after two differing updates), a config in an `/etc`
  subdirectory, and a symlinked config. Capture emerge output and the resulting file
  layouts. Verification: captures land under `tests/integration/fixtures/emerge-output/`
  (or referenced notes) and a new trap entry in `docs/portage-api-traps.md` records each
  fact as confirmed or corrected against the Portage-master findings (numbering, reuse on
  equal md5, `.*~`/`.*.bak` exclusions, host CONFIG_PROTECT value).
- [x] 1.2 Determine what the vdb CONTENTS entry records for a protected config after a
  conflict merge (live-file md5 vs new-default md5) and what that makes the
  live-vs-vdb flag mean. Verification: the observation is written into the task-1 trap
  entry; expected outcome — the `list_config_files_updates` row documentation is final,
  or the flag's phrasing is adjusted before group 3 lands.
- [x] 1.3 Verify the `.blk` errata on the stand: an upgrade of a CONFIG_PROTECT-protected
  package file with a changed template produces `._cfg0000_*`, never `.blk`.
  Verification: the capture shows the `._cfg` layout and the trap entry cites it.
- [x] 1.4 Apply the `.blk` errata: correct `INSTALL.md` (the "new template lands beside
  it as a `.blk` file" passage) and add a one-line errata note to ADR 0026 (factual
  correction; its decisions stand). Verification: `grep -rn "blk" INSTALL.md
  docs/adr/0026-gentoo-packaging.md` shows no live `.blk` claim outside the errata note.

## 2. Scanner and shared guidance

- [x] 2.1 Create `src/mcp_gentoo/config_updates.py` with the pending scanner:
  CONFIG_PROTECT/CONFIG_PROTECT_MASK through the settings facade (ADR 0003), glob
  `._cfg????_*`, `.*~`/`.*.bak` exclusions, live-path mapping by prefix strip, unreadable
  directories surfaced with a reason; a replaceable seam for the settings source so unit
  tests need no Portage. Verification: `uv run pytest tests/unit -k config_updates` is
  green covering discovery+mapping, the empty set, and the unreadable-directory reason.
- [x] 2.2 Add the shared guidance constant (values-vs-format rule plus the
  package-documentation and news pointers, design decision 9) and the vdb owner lookup
  (reverse CONTENTS scan; unknown owner reported honestly). Verification: unit tests
  green — the guidance constant is asserted verbatim in one place, the lookup resolves a
  fake-vdb fixture and reports unknown otherwise.

## 3. list_config_files_updates

- [x] 3.1 Implement the handler (rows: live path, all pending versions, owner CPV,
  live-vs-vdb flag per task 1.2, guidance; pagination per query conventions; read-only
  annotation, no session) and register it in `server.py`. Verification:
  `uv run pytest tests/unit -k config_updates` green for listed/empty/unknown-owner
  cases; the tool name appears in `build_server(...).list_tools()`.

## 4. get_config_update_diff

- [x] 4.1 Implement the handler (live path + optional pending selection defaulting to
  latest; unified diff; added/removed/changed counts; similarity ratio; guidance;
  truncation at the read limits with an explicit announcement and `read_file` pointers;
  `no_pending_update` refusal) and register it. Verification: unit tests green for diff
  content, version selection, refusal, and the truncation announcement; tool listed.

## 5. get_config_update_draft

- [x] 5.1 Implement the draft generator (two-way marker merge per design decision 5:
  identical regions byte-identical, diverging regions as `<<<<<<< current` / `=======` /
  `>>>>>>> update` blocks; scratch subdirectory, mode `0600`, deterministic per-conflict
  name with regeneration replacing the prior draft; protected-scratch refusal; cleanup
  hint; `no_pending_update` refusal; no session) and register it. Verification: unit
  tests green for pass-through, block content, `0600`, regeneration overwrite, and both
  refusals; tool listed.

## 6. update_package_configuration

- [x] 6.1 Implement the session gate and the guards: `no_active_session`;
  `no_pending_update` for a path without pending files; `unsupported_file_type` for a
  non-regular live path; `protected_path` (shared status, machine-readable rule, reason
  naming the pattern) for built-in and operator-protected targets. Verification: unit
  tests green for each refusal with nothing written; expected outcome — the guard suite
  matches the spec scenarios one-to-one.
- [x] 6.2 Implement the actions: `keep_existing` (delete every pending file, live
  byte-identical); `accept_new` (atomic install of the latest pending content per the
  ADR 0009 pattern — reuse the existing atomic-write helper — preserving the live
  owner/mode, then delete pending); `merge` with `draft_path` (validate: exists, under
  scratch, no unresolved markers → `invalid_draft_path` / `unresolved_markers`; then
  atomic install + pending deletion) and without it (manual-merge acknowledgment:
  pending deleted, live untouched); journal `record_success` with tool, parameters
  including optional `notes`, and response; refusals and failures never recorded.
  Verification: unit tests green for every action and journal seam assertion; tool
  listed.

## 7. Completed-run snapshot

- [x] 7.1 Wire the snapshot into the runner: a replaceable scan seam beside
  `_count_news`, taken once at the completed terminal state of real install/update runs
  only; `install_state` carries the snapshot; `install_status` grows the payload block —
  `updates_pending` with one row per conflicted path and its pending count,
  `no_updates_pending`, or `unavailable` with a reason; the pending reason names
  `list_config_files_updates` and carries the guidance rule; a scan failure never fails
  the run. Verification: unit tests with the seam replaced cover pending/quiet/
  unavailable and the pretend/uninstall/failed/cancelled exclusions; expected outcome —
  the `package-installation` delta scenarios pass as unit tests.

## 8. ADR, audit, docs page, README

- [x] 8.1 Write ADR 0027 (the fifth write boundary) per design decision 11: sanctioned
  writer scope (conflict paths only), atomic I/O, owner/mode preservation, protection
  wins, no subprocess, confmem untouched, rejected alternatives (etc-update/dispatch-conf
  shelling, full-content parameter, diff3 subprocess). Verification: the ADR exists with
  the next free number and is linked from `docs/config-file-updates.md`.
- [x] 8.2 Extend the boundary audit so `config_updates.py` is the only sanctioned writer
  of conflict resolutions. Verification: the audit test passes, and a scratch edit
  referencing the resolution write path from another module fails it.
- [x] 8.3 Write `docs/config-file-updates.md` (full contract: scanner semantics, tools,
  actions, statuses, guidance rule, boundary) and add it to the mkdocs nav.
  Verification: `make doc` builds with the page in the nav.
- [x] 8.4 Regenerate the README tools section between the `tools:start`/`tools:end`
  markers: the new block under the "Package installation" domain, the regeneration-map
  row, first-sentence summaries from the tool descriptions. Verification: manual review
  that the section equals `build_server(...).list_tools()` and every module links to its
  docs page.

## 9. Prompts

- [x] 9.1 Add `tests/prompts/groups/config-file-updates.md` — the Covers block and
  prompt text exercising: list → diff → documentation detour → draft → resolve; the
  manual `edit_file` merge path; `keep_existing` and `accept_new`; a `protected_path`
  refusal. Verification: `uv run pytest tests/unit/test_prompt_coverage.py` passes.

## 10. Integration and final checks

- [x] 10.1 End-to-end run on the QEMU stand: create a conflict with the test overlay,
  observe the snapshot in `install_status` after a completed update, walk the full flow
  through the MCP tools (list → diff → draft → merge), and confirm the resolved live
  file keeps the pre-update values. Verification: the stand capture shows the snapshot
  block, each tool response, and the final live file with old values intact.
- [x] 10.2 Full local gate. Verification: `make check` exits 0 (unit, lint, mypy
  strict, prompt coverage).

## Workflow follow-up

- Archive the change after the review requirements are satisfied; the configured
  `commit-and-push` lifecycle action runs automatically after archiving.