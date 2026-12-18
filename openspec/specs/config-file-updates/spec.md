# config-file-updates Specification

## Purpose

Governs the CONFIG_PROTECT conflicts package merges leave behind: discovery of pending
`._cfgNNNN_<name>` files, inspection through diffs and statistics, marker-merge drafts,
and session-gated resolution — under the rule that the values from before the update are
authoritative while the format is always the new one.

## Requirements

### Requirement: The pending scan mirrors Portage's conflict layout

The scan SHALL enumerate files matching `._cfg????_*` under each host CONFIG_PROTECT
directory minus CONFIG_PROTECT_MASK, as read through the typed Portage facade. Each
pending file SHALL map to its live config path — the same directory, the basename minus
the `._cfgNNNN_` prefix. A directory that cannot be read SHALL be surfaced with a
reason, never silently dropped.

#### Scenario: A conflict is discovered

- **GIVEN** `/etc/ssh/._cfg0000_sshd_config` exists on the host
- **WHEN** the scan runs
- **THEN** the pending file is reported with its live path `/etc/ssh/sshd_config`

#### Scenario: No conflicts are pending

- **WHEN** no CONFIG_PROTECT directory holds a `._cfg????_*` file
- **THEN** the scan reports an empty set with no error

#### Scenario: A protect directory cannot be read

- **WHEN** one configured CONFIG_PROTECT directory is unreadable
- **THEN** the result names the directory with a reason and reports the rest

### Requirement: list_config_files_updates enumerates pending conflicts

`list_config_files_updates` SHALL be read-only and require no session. Per
conflict it SHALL report: the live path, every pending version for that
path, the owning package from the installed database (unknown when the vdb
names none), and whether the live file matches the installed database's
record. The result SHALL carry the guidance rule once, at the top level.
Results SHALL paginate per the query conventions.

#### Scenario: Conflicts are listed with owners

- **GIVEN** a merge left `/etc/mcgtest.conf` pending
- **WHEN** the tool is called
- **THEN** the result carries one row naming the live path, the pending file(s), and the owning package CPV

#### Scenario: Ownership cannot be determined

- **WHEN** the installed database names no owner for a pending live path
- **THEN** the row reports the owner as unknown with a reason instead of omitting the row

### Requirement: get_config_update_diff reports the diff with statistics

`get_config_update_diff` SHALL accept a live config path and an optional
pending selection (defaulting to the latest) and SHALL report the unified
diff of the live file against the selected pending version, the line
statistics (added, removed, changed), and a similarity ratio. Read-only,
no session. A path without pending updates SHALL be refused with
`no_pending_update`; unreadable or oversized inputs SHALL be refused with
the file tools' classified filesystem statuses — both with a reason.

#### Scenario: A diff is reported

- **WHEN** the tool is called for a pending conflict
- **THEN** the result carries the unified diff, the statistics, and the guidance rule

#### Scenario: An older pending version is selected

- **GIVEN** two pending versions for one live path
- **WHEN** the call names the older one
- **THEN** the diff compares the live file against that version

#### Scenario: No pending updates for the path

- **WHEN** the tool is called for a path with no pending file
- **THEN** the response reports `no_pending_update` with a reason

#### Scenario: A file cannot be read

- **WHEN** the live or the pending file is unreadable or exceeds the full-read limit
- **THEN** the response refuses with the file tools' classified filesystem status and a reason naming the path

### Requirement: Diff output truncates only with an announcement

A diff exceeding the server's read limits SHALL be truncated with an explicit
announcement and a pointer to the `read_file` modes for the full texts — never a silent
cap.

#### Scenario: A huge config diff

- **WHEN** the diff between the live and pending files exceeds the read limit
- **THEN** the result announces the truncation and names the read tools for full access

### Requirement: get_config_update_draft produces a marker draft under scratch

`get_config_update_draft` SHALL generate a two-way merge draft under the scratch root: identical regions pass through unchanged, diverging regions become conflict-marker blocks naming the current and update sides. The response SHALL carry the draft path, the marker-block count, and a cleanup hint; no host state outside the scratch root SHALL change. Missing pending files SHALL be refused with `no_pending_update`; a protected scratch root SHALL be refused.

#### Scenario: A draft is generated

- **WHEN** the tool is called for a conflict whose two sides diverge in one region
- **THEN** the draft passes identical regions through and marks the diverging region with current/update blocks

#### Scenario: The scratch root is protected

- **WHEN** the configured scratch root falls under a protected path
- **THEN** the call is refused with a reason and no draft is written

### Requirement: A draft regeneration replaces the prior draft

Re-calling `get_config_update_draft` for the same conflict SHALL regenerate the draft,
replacing any prior draft and its in-progress edits, and the tool description SHALL warn
of this.

#### Scenario: The draft is regenerated

- **GIVEN** a draft exists for a conflict
- **WHEN** the tool is called again for the same conflict
- **THEN** a fresh draft replaces it and the response names the path

### Requirement: Drafts are owner-only and announced as temporary

Draft files SHALL be created owner-read/write only (`0600`) so secret-bearing config
content does not leak through world-readable scratch, and every draft response SHALL
carry the cleanup hint that the scratch root is temporary.

#### Scenario: A secret-bearing config is drafted

- **WHEN** a draft is generated for a mode-0600 config
- **THEN** the draft file is mode 0600 and the response carries the cleanup hint

### Requirement: Drafts require an active session and are journaled

`get_config_update_draft` writes a draft file under the scratch root and SHALL follow the query-conventions session-gate convention: refusing with `no_active_session` when no session is active, and recording each successful draft in the session journal.

#### Scenario: A draft without a session is refused

- **WHEN** the tool is called while no session is active
- **THEN** the result reports `no_active_session` and no draft is written

#### Scenario: A draft is journaled

- **GIVEN** an active session
- **WHEN** a draft is generated successfully
- **THEN** the session journal carries the call record naming the draft path

### Requirement: update_package_configuration requires a session and journals resolutions

`update_package_configuration` SHALL apply the query-conventions session-gate convention to its resolutions — the shared refusal and journaling duty, not restated here. Its journal delta: the optional `notes` parameter SHALL be carried in the journal entry when provided.

#### Scenario: Resolution without a session

- **WHEN** the resolver is called while no session is active
- **THEN** the response reports `no_active_session` and nothing changes

#### Scenario: A resolution is journaled

- **GIVEN** an active session
- **WHEN** a resolution succeeds with notes
- **THEN** the journal carries the tool, the parameters including the notes, and the response

### Requirement: The resolver acts only on existing conflicts

The resolver SHALL refuse a path with no pending `._cfg` file with `no_pending_update`:
it resolves conflicts, not arbitrary configs. A live path that is not a regular file
SHALL be refused with `unsupported_file_type`, naming the type and a reason.

#### Scenario: No conflict to resolve

- **WHEN** the resolver is called for a path with no pending file
- **THEN** the response reports `no_pending_update` and no file changes

#### Scenario: The live path is a symlink

- **WHEN** the resolver is called for a symlinked live config
- **THEN** the response reports `unsupported_file_type` naming the type and nothing changes

### Requirement: Protected paths refuse with the standard protection status

When the target path is covered by the protection model — built-in or operator
`[protected_paths]` — the resolver SHALL refuse with the `protected_path` status, the
machine-readable rule, and a reason naming the pattern: the same shape the file tools
use. The draft flow remains the only resolution path for such configs.

#### Scenario: An operator-protected config

- **GIVEN** the operator protects `/etc/ssh` through `[protected_paths]`
- **WHEN** the resolver is called for a pending conflict under it
- **THEN** the response reports `protected_path` naming the pattern and no file changes

### Requirement: keep_existing discards the pending updates

`keep_existing` SHALL delete every pending `._cfg` file for the named path and leave the
live file byte-identical.

#### Scenario: The update is discarded

- **GIVEN** a pending conflict with two pending versions
- **WHEN** the resolver is called with `keep_existing`
- **THEN** both pending files are deleted, the live file is unchanged, and the response reports ok

### Requirement: accept_new installs the latest pending over the live file

`accept_new` SHALL install the latest pending version's content over the live file
atomically, preserving the live file's owner and mode, and SHALL delete the pending
files for the path afterwards.

#### Scenario: The new default wins

- **GIVEN** a pending conflict on a mode-0600 live file
- **WHEN** the resolver is called with `accept_new`
- **THEN** the live file carries the pending content, keeps mode 0600 and its owner, and no pending file remains

### Requirement: merge installs a validated resolved draft

`merge` with a `draft_path` SHALL validate the draft — it exists, lies under the scratch
root, and carries no unresolved conflict markers — before installing it over the live
file atomically with owner and mode preserved, then deleting the pending files. A draft
with unresolved markers SHALL be refused with `unresolved_markers`; a missing or foreign
draft SHALL be refused with `invalid_draft_path`.

#### Scenario: A resolved draft is installed

- **GIVEN** an edited draft without markers for a pending conflict
- **WHEN** the resolver is called with `merge` naming the draft
- **THEN** the live file carries the draft content, keeps its owner and mode, and no pending file remains

#### Scenario: Markers were left unresolved

- **WHEN** the merge names a draft still carrying conflict markers
- **THEN** the response reports `unresolved_markers` naming the draft and nothing changes

#### Scenario: The draft is foreign

- **WHEN** the merge names a path outside the scratch root
- **THEN** the response reports `invalid_draft_path` and nothing changes

### Requirement: merge without a draft acknowledges a manual merge

`merge` without a `draft_path` SHALL acknowledge that the caller merged the live file
directly through the file tools: the pending files are deleted, the live file is
untouched, and the journal records the acknowledgment. The server SHALL NOT claim to
verify the merge — the acknowledgment is the caller's statement, and `notes` carries its
rationale.

#### Scenario: The manual merge is acknowledged

- **GIVEN** the caller edited the live file with `edit_file`
- **WHEN** the resolver is called with `merge` and no draft path
- **THEN** the pending files are deleted, the live file is untouched, and the journal records the acknowledgment with any notes

### Requirement: Conflict-facing guidance carries the values-vs-format rule

Every response that presents a pending conflict — the list guidance, the diff result,
the draft result, and the completed-run snapshot reason — SHALL carry the rule that the
correct values are the ones from before the update while the format is always the new
one, and SHALL point at the package-documentation and news tools before a format-level
merge.

#### Scenario: Guidance reaches the caller

- **WHEN** any conflict-facing result is returned
- **THEN** it carries the rule text and the documentation/news pointers

#### Scenario: The guidance is unconditional

- **WHEN** a diff result is returned for any conflict
- **THEN** it names the documentation and news tools regardless of the statistics, which let the caller judge the scale of the change
