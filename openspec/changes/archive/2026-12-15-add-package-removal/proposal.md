# Proposal

## Why

The service can install and update packages but has no way to remove them.
Removal is the most destructive operation the service performs, and two
properties make a naive one dangerous: `emerge --unmerge` does not fully
clean the files a package leaves behind (runtime files, config backups,
generated data), and the vdb entry that lists those files is destroyed by
the unmerge itself — afterwards no tool can say which files belonged to the
package. The service needs a removal path that is safe by construction yet
can still perform the dangerous operations, each gated on explicit operator
approval.

## What Changes

- New tool `uninstall_packages_check`: a synchronous, host-read-only
  planning call. It accepts package atoms, a user set, or the orphan scope
  (the same definition `search_packages` uses — installed but absent from
  every tree), resolves the request to the concrete installed CPVs with
  their slots (marking the active slot when a package is installed in
  several), flags members of `@system` and reverse dependencies of still
  installed packages, and collects each package's file list (vdb CONTENTS
  plus runtime files, via the existing `portage_files` adapter). The full
  snapshot is written to the active session's journal, so the file list
  survives the unmerge that destroys the vdb entry.
- New tool `uninstall_packages`: starts an asynchronous `emerge --unmerge`
  run over the operator-chosen concrete packages and refuses with
  `check_required` when the session journal carries no check record
  covering them — the two-phase contract, structural operator approval. It
  shares the single run slot with install, update, and pretend runs (same
  guards, journaling, cancellation), and refuses `@system` members unless
  `allow_system_removal` is explicitly set — operator-command-only, the
  `emptytree` and `cancel_install` pattern.
- New tool `uninstall_status`: the polling window for uninstall runs. A
  completed run diffs the journal snapshot against the disk and reports the
  leftover files, which the LLM presents to the operator; cleanup then goes
  through the existing `delete_path` tool — no new mutation tool.
- `install_state.RunKind` gains `uninstall`; the runner gains the unmerge
  argv mapping and a marker set verified against a real host. Uninstall
  runs carry no news snapshot and no `pretend` mode — the check call is the
  planning mode.

## Capabilities

### New Capabilities

- `package-removal`: the two-phase removal lifecycle — check (resolution,
  risk flags, journal snapshot), the gated asynchronous unmerge, status
  with leftover-file reporting, and the operator-approval gates around the
  dangerous paths.

### Modified Capabilities

- `package-installation`: the "One active run at a time" requirement gains
  uninstall runs — the single slot is shared by install, update, pretend,
  and uninstall runs, and an `install_in_progress` refusal names whichever
  kind holds the slot. The `install_status` and `cancel_install` requirement
  texts are kind-agnostic and stay as they are; `install_status` may surface
  an uninstall run by its `kind`, while tool descriptions direct uninstall
  polling to `uninstall_status`.
- `session-history`: the journal recording duty extends beyond host
  mutations to the uninstall check's planning call: its journal entry
  carries the full file snapshot, never capped, independently of the
  paginated tool response.

## Impact

- A new handler module following the `package_install.py` pattern, plus
  extensions to `install_runner.py` and `install_state.py` for the
  uninstall kind. Portage access stays behind the typed facade
  (`portage_files`, `portage_read`, `portage_sets` adapters); the
  Portage 3.x API that reveals a package's active slot must be verified
  against the host during implementation, not assumed.
- Refusal vocabulary: new `check_required`; `invalid_atom`, `invalid_set`,
  `sync_in_progress`, and `install_in_progress` are reused per the existing
  conventions.
- Docs and catalogs: a docs page for the capability, README tools-section
  regeneration between the `tools:start`/`tools:end` markers, a
  `tests/prompts/` review for the three new tools, and a short ADR for the
  two-phase removal contract (check-first gate plus the journal snapshot)
  as a load-bearing decision.
- Environment constraints to verify on the QEMU test host during
  implementation, not assumed: the `emerge --unmerge` output markers (the
  project verifies every marker set against a real host) and exactly which
  file classes survive an unmerge on this system.
- No new dependencies, no configuration changes, no logging changes;
  secrets are untouched.