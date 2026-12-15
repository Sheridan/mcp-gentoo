# 0025. The two-phase package removal contract

The service could merge packages but could not remove them, and removal is
the one operation whose evidence does not survive it: `emerge --unmerge`
deletes the vdb entry that lists a package's files, and it does not delete
everything — files the database never recorded (runtime data, runtime-created
configuration) stay on disk as orphans of an uninstalled package. This ADR
records the contract the removal capability (`add-package-removal`) commits
to: the dangerous operation stays available, but no path to it exists without
the operator having seen what it would destroy.

What this commits to:

- **Removal runs as an `emerge --unmerge` subprocess; the server never
  unmerges in-process.** [ADR 0003](0003-typed-portage-facade.md)'s
  API-vs-subprocess split and [ADR 0024](0024-installation-run-model.md)'s
  run model apply unchanged: one slot shared by install, update, pretend, and
  uninstall runs, the pid file and orphan detection, fail-fast, and the
  journal's deferred record. The jobs gate does not apply — unmerge compiles
  nothing — and uninstall runs carry no news snapshot, because removing
  packages changes no tree.
- **No unmerge without a check.** `uninstall_packages_check` is a synchronous,
  host-read-only call that resolves a removal request — atoms, a user set, or
  the orphan scope — to the concrete installed CPVs and slots, and records the
  result in the session journal. `uninstall_packages` accepts only concrete
  packages and refuses with `check_required` unless the session's journal
  carries a check record covering them. Operator approval is therefore
  structural, not textual: the list the operator saw is the list that is
  removed. The check *is* the planning mode; uninstall runs have no
  `pretend`.
- **The file snapshot lives in the journal, not beside it.** The check records
  every resolved package's full file list — database contents plus runtime
  files, via the typed `portage_files` adapter — as its journal entry, uncapped
  and independent of the paginated tool response. The journal is the session's
  durable memory ([ADR 0021](0021-session-audit-journal.md)), so the snapshot
  outlives both the vdb entry and a daemon restart. A separate snapshot file in
  the data directory was rejected: it would duplicate the journal's machinery
  and lose the session scoping.
- **Leftovers are discovered by diff, never predicted.** `uninstall_status`
  diffs the journal snapshot against the disk when a completed run is first
  observed and reports the surviving files per package. The verified behavior
  of the unmerge is that it removes every recorded file, the package's own
  empty directories, the vdb entry, and the `@world` reference — and leaves
  whatever CONTENTS never recorded. Predicting the surviving classes per
  package would be a losing game; diffing needs no prediction.
- **Cleanup reuses the protection model instead of adding a tool.** Surviving
  files are removed with the existing `delete_path`, upon the operator's
  confirmation, so every deletion carries the path-protection checks and its
  own audit entry. A batch removal tool was rejected: it would widen the
  mutation surface to save the client a loop.
- **The dangerous paths keep the textual operator gates.** Removing a
  `@system` member refuses with `system_set_protected` unless
  `allow_system_removal` is explicitly true, documented as "only upon an
  explicit operator command" — the `emptytree` and `cancel_install` pattern,
  since the authorization spec leaves operator gates textual. System membership
  and reverse dependencies are *flagged* by the check and never silently
  protected: `emerge --unmerge` does not check what depends on a package, and
  recreating `depclean`'s protection would be a different capability.