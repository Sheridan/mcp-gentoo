# Design

## Context

See proposal.md — Why. The sync-guard machinery already exists and is
load-bearing: `sync_state.is_syncing()` (in-memory phase plus PID-file liveness,
because `emerge --sync` takes no Portage lock — ADR 0010, design decision 7 of
`add-repositories`), the `guard_during_sync` decorator in `sync_guard.py`
(mirrors sync/async handler kind, preserves signature and docstring through
`functools.wraps`), and the shared refusal payload
`sync_state.guard_response()` (`sync_in_progress` plus the LLM-phrased reason).
Two tool families read tree data without ever consulting the predicate:

- the nine `package.license` tools: four readers scan the repositories'
  `licenses/` directories (`scan_license_names`) and merged `license_groups`
  (`_merged_groups` over `profiles/license_groups`); the four writers validate
  the name against that same inventory inside their shared pipeline
  (`_write_license`: session gate → adapter → shape → journal) before writing
  `/etc/portage/package.license`;
- `set_profile`: its target validation reads `profiles/profiles.desc`
  (`_is_declared` → `_read_desc`), checks the profile directory's existence,
  and reads the `deprecated` marker — all repository tree content — before
  spawning `eselect profile set`.

The established gate order for mutating tools is session → sync:
`package_uninstall` checks `session_journal.current_session()` and then
`sync_state.guard_response()`, and `package_install._prelaunch` orders session
gate → sync guard → jobs gate. `docs/profiles.md` currently documents the
opposite position for the switch ("the switch is not guarded during
synchronization … switching profiles does not touch tree data") — a rationale
about the mutation target that never addressed the validation reads.

## Goals / Non-Goals

**Goals:** every tool that reads repository tree content — to report it or to
decide on it — refuses with `sync_in_progress` while a sync runs; the
convention wording in `query-conventions` says so explicitly so the class of
"validation reads" cannot drift again.

**Non-Goals:** the reverse race (sync starting while an install run is in
progress) — separate concern, not captured here; reclassifying the
settings-snapshot config writers (`package_keywords`, `package_masks`,
`package_use_flags`, `package_env`) — the project's existing classification
holds (see decision 4); any change to the sync machinery itself — the tracker,
PID file, and payload are reused as-is.

## Decisions

### 1. Decorator for the license readers, explicit check after the session gate for the writers and the switch

The four license read tools have no session gate, so they take
`@guard_during_sync` exactly like the other guarded readers (news, profiles
listing/description, `get_set`). The four license writers and `set_profile`
have session gates, and the decorator would fire the sync refusal *before* the
session refusal — inverting the established session → sync order. They get an
explicit `sync_state.guard_response()` check immediately after the session
gate: for the writers inside the shared `_write_license` pipeline (one insert
covers all four), for the switch inside `handle_set_profile` before `_switch`.

*Alternative considered:* decorate all nine license handlers and reorder the
session gate below the decorator — rejected: the order would then contradict
`package_uninstall` and `package_install._prelaunch`, and the session refusal
is the more specific diagnosis for a sessionless caller.

### 2. License writers are guarded whole-tool, not validation-only

The writers' verdicts depend on the tree inventory: mid-sync, a license the
new tree renames or drops could still validate (writing a config record the
completed tree no longer supports), or a license the sync adds could be refused
`license_not_found`. Guarding the whole call after the session gate refuses
honestly ("try again after the sync completes") and keeps one behavior per
tool.

*Alternative considered:* proceed with the write but skip or relax name
validation during a sync — rejected: a record written against a stale
inventory is exactly the inconsistency the guard exists to prevent, and a
second validation mode per tool is more contract surface than the convention
needs.

### 3. `set_profile` is guarded whole-call, reversing the documented position

The switch's decision gate reads tree content (`profiles.desc`, directory
existence, `deprecated`). A mid-sync verdict could accept a target the
completed sync undeclares or rejects one it declares — and the switch decides
what every later build resolves against. The guard fires after the session
gate and before `eselect profile set` is spawned, so the selection is provably
unchanged on refusal. `docs/profiles.md`'s "not guarded during synchronization"
paragraph is rewritten in this change (it becomes false), and the profiles spec
delta carries the new requirement; ADR 0020 says nothing about sync, so no ADR
contradiction exists to resolve.

*Alternative considered:* keep the switch unguarded and accept mid-sync
validation — rejected: it is the same failure mode as the unguarded readers,
and the user-facing consequence (a wrong profile selected host-wide) is the
most expensive of the two families.

### 4. The tree/config boundary keeps its existing line: direct repository-content reads are tree reads

Guarded: calls that read repository content directly — the `licenses/`
inventory, `license_groups`, `profiles.desc`, profile directories, ebuild
trees. Not guarded: calls that read the settings snapshot (`portage.config()`
over make.conf, profiles-as-effective-config, `/etc/env.d`), the atom/flag
grammars, or `/etc/portage` configuration files — the classification the
spec already fixes by keeping `get_portage_environment`, `list_sets`, and the
config writers callable mid-sync. The litmus test for future tools: *does the
call read repository content to report or decide? Guard it; does it read
effective configuration? Leave it.* This is why the keyword/mask/use-flag/env
writers stay out of scope even though their settings snapshot touches profile
files: the project has already ruled those reads configuration-side.

*Alternative considered:* guard every tool that transitively reads a profile
file — rejected: it would contradict the existing `query-conventions` scenario
that keeps the environment report callable, and expand this change past the
scope the user confirmed.

### 5. Reuse the shared predicate and payload; no new status, reason, or ADR

All eight guards call `sync_state.guard_response()` (directly or through the
decorator), reusing the single `sync_in_progress` status and the existing
LLM-phrased reason. No new ADR: the change applies ADR 0010's recorded
decision to two more families rather than altering the architecture, and the
convention refinement is carried by the `query-conventions` spec delta.

### 6. Test placement follows the project rule

Unit tests stay Portage-free: the refusal path returns the payload before any
Portage import, so the existing `sync_env` fixture pattern of
`tests/unit/test_sync_guard.py` covers refuse-under-fake-sync and
pass-through-when-idle for each new guard, plus the two ordering cases
(no session + sync → `no_active_session` wins) and the
`list_configured_licenses` stays-callable case. Real-Portage behavior (a live
sync actually refusing the license tools) belongs in `tests/integration` on
the QEMU stand, per the testing rule.

## Risks / Trade-offs

- [License writes and profile switches become unavailable for the duration of
  a long sync] → Accepted and consistent: install, update, and uninstall
  already behave this way; the reason text directs the client to retry after
  completion, and `sync_status` reports progress.
- [The `docs/profiles.md` rationale reversal looks like a behavior regression
  to a reader of old docs] → Mitigated in-change: the paragraph is rewritten
  with the validation-reads rationale, and the spec delta records the
  requirement.
- [Future tools misclassify a settings-snapshot read as a config read, or a
  repository-content read as safe because the mutation target is config] →
  The query-conventions delta states the validation-reads rule explicitly and
  decision 4's litmus test is recorded here for reviewers.
- [Guard inserted after the session gate could be forgotten in a future
  writer that duplicates rather than reuses `_write_license`] → The unit tests
  assert the refusal payload per tool, so a divergent new writer fails the
  suite.

## Migration Plan

No deployment step: the daemon picks the behavior up on restart, no state,
config, or on-disk format changes, and the sync machinery is untouched.
Rollback is a revert of the implementation commit; no data migration exists to
undo. Docs (`docs/package-license.md`, `docs/profiles.md`,
`docs/query-conventions.md`, and the sync-guard section of
`docs/repositories.md` if its enumeration is extended) update in the same
change so documentation and behavior never disagree.