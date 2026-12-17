# 0030. The depclean contract

The service could merge and remove packages, but it could not clean the
host of packages the dependency graph no longer needs: superseded slots
and orphaned build dependencies accumulate, and `emerge --depclean` run by
hand lives outside the server — ungated, unjournaled, invisible to the
client. Depclean is also the one removal whose target set the operator
cannot enumerate in advance: the resolver computes it. This ADR records the
contract the depclean capability (`add-package-depclean`) commits to —
ADR 0025's safety philosophy extended to a resolver-driven operation, with
the two decisions that extension forces.

What this commits to:

- **The planner is a subprocess pretend run; the depclean semantics stay
  upstream's.** Depclean has no typed public API — the implementation lives
  in the private `_emerge` package — so ADR 0003's API-vs-subprocess split
  leaves exactly one faithful path: `emerge --depclean --pretend`, whose
  answer carries every upstream protection (world, system, bdeps defaults)
  baked into the list. The run model (ADR 0024) is extended by one kind;
  the pretend phase shares the single slot, and the planner runs without
  `--verbose`: verified on the stand, the verbosity only adds a keep-reason
  dump for every installed package and prints nothing the removal block
  lacks (trap 70).
- **The executor is the unmerge of the checked set, not a native re-run.**
  `depclean` runs `emerge --unmerge` over exactly the cpvs the most recent
  finished-and-successful check record covers. A native `emerge --depclean`
  executor would recompute the set at run time — the operator could
  approve list X and remove list Y — making the approval textual. The
  unmerge of the checked set keeps ADR 0025's structural principle: the
  list the operator saw is the list that is removed. The accepted price is
  a drift window between check and run: revalidation catches vanished
  targets (`not_installed`), and a package that *became* needed is
  documented staleness — re-checking is cheap.
- **The tool takes no package arguments.** Depclean is a global operation:
  its target set is the resolver's answer, not a caller-provided list. A
  selection argument would make the tool a flavored `uninstall_packages`
  and duplicate the native protection workflow — a package the operator
  keeps is protected by adding it to world (`emerge --noreplace`) and
  checking again.
- **The gate reads the latest check record, never a union.** `depclean`
  refuses `check_required` unless the most recent `depclean_check` record
  is finished and successful. Uninstall's union coverage exists because its
  check resolves several scopes the operator chose; depclean has a single
  scope (the resolver's fixed point), so re-checking supersedes rather than
  adds — an older successful record does not cover a later failed one.
- **The check record is runner-finalized, and the cleanup reuses the
  protection model.** The check is asynchronous, so its record is written
  unfinished at start and finalized exactly once by the runner at the
  planner run's end with the full decision snapshot (cpv from the removal
  block; slot and the file inventory from the vdb and the `portage_files`
  adapter — the block carries identity and version only, traps 69–70); the
  session-history capability carries the asynchronous planning-call duty.
  Leftovers are discovered by diffing the snapshot against the disk and
  removed with `delete_path` upon the operator's confirmation — ADR 0025's
  model, unchanged.
- **Failure classification stays minimal.** `lock` and `unknown`: both
  verified abort classes (set-configuration errors, unresolved
  dependencies) exit 1 before any removal list and surface their raw lines
  under `unknown` (trap 71). Unrecognized markers and reasons surface raw,
  never dropped.