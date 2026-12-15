# Tasks

Design note: this change is spec-text only — no code, no new dependencies, no
migration, and every wording decision is already carried by the delta specs
and the proposal's recorded owner rulings — so the design artifact's own
creation condition does not apply and design.md is deliberately skipped.

## 1. Docs alignment

- [x] 1.1 Update `docs/filesystem-tools.md`: the search name pattern matches each entry's full path (directory components included), not just the basename — align the wording with the updated filesystem-tools spec. Verification: `make doc` builds; the page's search section matches `openspec/specs/filesystem-tools/spec.md` after sync; grep finds no stale "matched by name" phrasing in the search context.
- [x] 1.2 Update `docs/package-source-extraction.md`: the scratch layout is the flattened CPV `<category>-<package>-<version>` under the scratch root, not `<pf>`. Verification: `make doc` builds; grep finds no `<pf>` in the page; text matches the updated package-source-extraction spec.
- [x] 1.3 Review the docs pages of the other thirteen affected capabilities (package-sets, package-keywords, package-masking, package-license, package-use-flags, use-flags, repositories, portage-compat, host-information, toolchains, package-documentation, session-history, package-removal) for wording that restates a changed requirement (set-name grammar, `not_found` second case, journal/session gates, wildcard consolidation, "between" position rule, documented USE_EXPAND values, probe carve-out, compat carve-out, NFS/CIFS + DMI scope, `unsupported` status, maintainer emails in map detail, `unreadable` state, finalization mechanism, runner-side uninstall finalization) and align it. Verification: `make doc` builds; a review pass over the thirteen pages finds no contradiction with the deltas; grep for the superseded phrases returns nothing.

## 2. README status block

- [x] 2.1 Rewrite the under-development status block (README lines 5-12): installation, updates, and removal are landed (`install_packages`, `install_updates`, `uninstall_packages*` are in the registry); dependency cleaning (depclean) is the only unlanded piece of direct package management — or remove the block per its own rule if depclean is deemed out of the block's scope. The `tools:start`/`tools:end` catalog section must not change. Verification: manual review — the block no longer claims removal is unimplemented; `awk '/tools:start/,/tools:end/' README.md` is byte-identical to before.

## 3. Final verification

- [x] 3.1 `openspec validate update-stale-specs` passes with all fifteen deltas accepted. Verification: command exits 0.
- [x] 3.2 `make doc` and `make test-unit` pass after the docs and README edits (prompt coverage is unaffected — no tool changed). Verification: both commands exit 0.

## Workflow follow-up

- Archive the change (`openspec-archive-change`): the fifteen deltas sync into `openspec/specs/`, then the lifecycle's commit-and-push action commits the archived change and synced specs.
- The companion change `fix-spec-code-drift` carries the code side; its tasks are independent of this one and can be applied in either order.