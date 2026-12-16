# Proposal

## Why

The `query-conventions` sync-guard convention requires a tool that reads the
package tree to refuse with `sync_in_progress` while a synchronization is
mutating it, rather than report a view of a tree mid-modification. Two families
violate that convention today. Eight of the nine `package.license` tools read
the tree — `list_licenses`, `list_license_groups`, `show_license`, and
`show_license_group` scan the repositories' `licenses/` inventory and
`profiles/license_groups`, and the four writers (`accept_license`,
`decline_license`, `accept_license_group`, `decline_license_group`) validate a
name against that same tree inventory before writing configuration. And
`set_profile` validates its target against tree data — `profiles/profiles.desc`,
the profile directory's existence, the `deprecated` marker — before running
`eselect profile set`. Both families report or decide on a tree that a sync is
actively rewriting, so a license inventory or a profile declaration can be read
half-applied. This change closes both holes so the convention is sealed.

This introduces spec-level behavior (new refusals in three capabilities); it is
not pure tooling, so `skip_specs` is not set.

## What Changes

- Guard the four tree-reading license tools (`list_licenses`,
  `list_license_groups`, `show_license`, `show_license_group`) so they refuse
  with `sync_in_progress` while a synchronization runs.
- Guard the four license writers (`accept_license`, `decline_license`,
  `accept_license_group`, `decline_license_group`) so they refuse with
  `sync_in_progress` while a synchronization runs — their name validation reads
  the tree's `licenses/` inventory, so the guard fires before that read, after
  the existing session gate (the `package_uninstall` session→sync order).
- Leave `list_configured_licenses` callable during a sync: it reads only
  `/etc/portage/package.license` (configuration), matching the convention's
  "configuration-only tools remain callable" rule.
- Guard `set_profile` so its tree validation refuses with `sync_in_progress`
  while a synchronization runs — before `eselect profile set` is spawned. This
  reverses the documented position in `docs/profiles.md` that "the switch is not
  guarded during synchronization."
- Clarify the `query-conventions` sync-guard convention: a tool that reads tree
  data to validate a write refuses during a sync just like a tool that returns a
  tree view; a configuration mutation target does not exempt a tool that reads
  the tree to decide.

Out of scope (not part of this change): the reverse race — a sync starting while
an install run is in progress — and reclassifying the settings-snapshot config
writers (`package_keywords`, `package_masks`, `package_use_flags`, `package_env`),
which the project already classes as configuration-side.

## Capabilities

### New Capabilities

_None — this change modifies existing capabilities._

### Modified Capabilities

- `package-license`: a new requirement that the eight tree-reading or
  tree-validating license tools refuse with `sync_in_progress` while a
  synchronization runs, and that the configuration-only `list_configured_licenses`
  remains callable.
- `profiles`: the existing "Profile listing and description refuse during
  synchronization" requirement is extended to cover the profile switch
  (`set_profile`), whose target validation reads tree data.
- `query-conventions`: the "Tree-reading tools refuse while a synchronization
  runs" requirement is clarified to cover a tool that reads tree data to validate
  a write, not only one that returns a tree view.

## Impact

- **Code:** `src/mcp_gentoo/package_licenses.py` (guard eight handlers),
  `src/mcp_gentoo/profiles.py` (guard `handle_set_profile`). No new modules;
  both reuse `sync_state.guard_response()` / the `guard_during_sync` decorator
  and the typed Portage facade (ADR 0003) unchanged.
- **Specs:** delta specs for `package-license`, `profiles`, `query-conventions`.
- **Docs:** `docs/package-license.md`, `docs/profiles.md` (retract the
  "not guarded during synchronization" statement), `docs/query-conventions.md`
  and the `docs/repositories.md` sync-guard section (extend the enumerated
  guarded tools).
- **Tests:** unit refusals per guarded tool following the `test_sync_guard.py`
  pattern (refuse under a fake sync, proceed when idle); real-Portage refusal
  belongs in `tests/integration` (QEMU stand) per the project's testing rule,
  not assumed from unit tests alone.
- **Conventions touched:** Portage access (tools keep reading through the typed
  facade; the guard sits at the handler layer) and query conventions (the sync
  guard is sealed). Logging, packaging, deployment, and secrets are untouched.
- **Environment constraint (code-verified, not assumed):** the guard predicate
  is `sync_state.is_syncing()` — a daemon in-memory phase check plus a PID-file
  liveness probe, because `emerge --sync` takes no Portage lock (established in
  `add-repositories` design decision 7). The license inventory and `set_profile`
  validation were confirmed by source to read repository content directly
  (`os.scandir` of `licenses/`, `profiles/profiles.desc`, profile-directory
  existence); live-sync misbehavior is what the integration suite will confirm
  is fixed on the target stand.