# Design

## Context

See proposal.md — Why. The audit established that the code, not the specs,
is wrong in all twelve places; this design fixes the how. Current state that
shapes the approach:

- `handle_install_status` (`package_install.py:516`) reads `install_state.status()`
  with no `run.kind` filter, while its mirror `handle_uninstall_status`
  (`package_uninstall.py:778`) already filters (`run.kind is not
  RunKind.UNINSTALL` → the idle/orphan path). `RunKind` is
  `INSTALL | UPDATE | UNINSTALL`; `pretend` is a mode, not a kind.
- `sync_state.is_syncing_repository` (`sync_state.py:257`) returns `False`
  whenever the in-memory phase is not `RUNNING`, while `is_syncing()` and
  `try_begin()` in the same module both also consult `_pid_file_alive()` for
  orphaned subprocesses. The PID file carries the pid only — not the
  repository names.
- `_latest_build_dir` (`package_build_diagnostics.py:144`) filters
  `${PORTAGE_TMPDIR}/portage/<cat>/` entries with `name.startswith(f"{pkg}-")`;
  the `run_output` branch beside it matches exactly via `_catpkg(cpv)`.
  `portage.versions.catpkgsplit` (verified on the host, Portage 3.0.83)
  splits `dev-libs/openjdk-1.8.0` → `('dev-libs','openjdk','1.8.0','r0')`
  and `dev-libs/openjdk-bin-25` → `('dev-libs','openjdk-bin','25','r0')`.
- The keywords covering-wildcard gate (`portage_keywords.py:552`) tests
  `not set(record.tokens).isdisjoint(tokens)`; `_materialized_tokens`
  (`portage_keywords.py:317`, trap 32) already defines a tokenless record as
  `~` plus each host `ACCEPT_KEYWORDS` token, and the merge logic uses it.
- `session_journal.add_comment` (`session_journal.py:584`) takes
  `str(_now_us())`; `record_call` takes its id from `_next_id_us()`
  (`session_journal.py:215`) under the same lock — the monotonic guard the
  module docstring promises for both.
- `check_mutation` (`path_protection.py:521`) runs
  `root_rule_violation, pseudo_filesystem_violation`, then own-config,
  data-dir, patterns. `special_file_violation` (`path_protection.py:395`) is
  defined and unit-tested but never called from `check_mutation`; special
  files are only caught later, inside the file-tool workers
  (`file_tools.py:1206` `_classify_or_refuse`) — unreachable for `/dev`
  paths, where the pseudo rule returns first. The filesystem-protection
  requirement has two clauses: other paths under the pseudo trees →
  `protected_path`; special files such as device nodes → `special_file`.
- `inspect_package` and `get_*_dependencies` accept their atom unvalidated
  (rejected forms fall through `portdb.cp_list` to `package_not_found`);
  `portage_read.is_valid_atom` (`portage_read.py:1576`) already exists, is
  `Atom`-based, and was verified on the host. `InspectionStatus` and
  `DependencyStatus` have no `INVALID_ATOM` member.
- `file_tools._create_sync` passes `-1` (inherit) for omitted owner/group;
  the atomic-write path (`file_tools.py:1171`) already carries chown/chmod
  steps. The production daemon runs as root (systemd); unit tests and dev
  runs do not.
- `host_info_network._ipv4_addresses` uses per-interface
  `SIOCGIFADDR`/`SIOCGIFNETMASK` (primary only; verified working on this
  host). IPv6 already enumerates from `/proc/net/if_inet6`.

## Goals / Non-Goals

**Goals:**

- Each fix converges code onto an existing spec requirement, with a unit
  test pinning the spec scenario that previously had no coverage.
- Every behavioral nuance not dictated by a spec (check order, non-root
  fallback, mechanism choice) is decided here, with evidence.

**Non-Goals:**

- No spec text changes (companion change `update-stale-specs` owns those).
- No new tools, arguments, or config keys; no README tools-catalog
  regeneration (no tool added, renamed, or removed).
- No integration-test infrastructure changes; existing QEMU suites absorb
  the D5 verification.

## Decisions

1. **C1 — kind filter mirrors the uninstall side.** In `handle_install_status`,
   a `run.kind is RunKind.UNINSTALL` result takes the same idle/orphan path
   the `run is None` branch takes. Alternative considered: an explicit
   `other-kind` status — rejected: `uninstall_status` is the removal
   capability's window (package-removal spec), and the installation spec's
   vocabulary has no uninstall states.
2. **C2 — orphan detection is conservative for every repository.**
   `is_syncing_repository` gains the `_pid_file_alive()` check the sibling
   predicates have: when the phase is not `RUNNING` but a PID file names a
   live process, every repository refuses removal. The PID file does not
   record repository names, and an auto-sync tracks none, so "any may be
   mid-write" is the module's own existing rule (design decision 7 of
   `sync_state`). Alternative considered: write repository names into the PID
   file for precise attribution — rejected as a larger state-format change;
   over-refusal is safe and self-clears when the orphan dies.
3. **C3 — exact package-name match via `catpkgsplit`.** The scan branch
   parses each candidate directory as `<cat>/<name>` with
   `portage.versions.catpkgsplit` and keeps entries whose package name equals
   the requested one; unparseable names are skipped (they are not work
   directories of this package). `catpkgsplit` is a pure function — it joins
   the typed Portage surface per ADR 0003's API rule (no subprocess).
   Alternative considered: "remainder after the prefix contains no `-`"
   heuristic — rejected: fragile for package names containing `-` and for
   version grammars; `catpkgsplit` is Portage's own split, verified on the
   host.
4. **C4 — the gate sees materialized tokens.** The covering-record test runs
   `record.tokens` through `_materialized_tokens(record.tokens,
   host_accept_keywords)` before the disjointness check, exactly as the merge
   planner does. Alternative considered: keep the gate lexical and tighten
   the merge instead — rejected: the spec's `covered_by_wildcard` is defined
   by what a record *grants*, and a tokenless record grants `~arch` on this
   host.
5. **C5 — comments take ids from the monotonic guard.** `add_comment` uses
   `_next_id_us()` under `_journal_lock`, matching `record_call`. No
   alternative: the module docstring already promises it and the
   "first is unchanged" scenario requires it.
6. **D1 — the special-file clause wins inside the pseudo trees.** Within
   `pseudo_filesystem_violation`, a mutation target that is a special file
   (device node, fifo, socket) returns the `special_file` violation before
   the `protected_path` catch-all — the requirement's own second clause, and
   the owner's decision ("mutations are forbidden; `special_file` per the
   spec scenario"). Checks outside the pseudo trees keep their current order;
   `_classify_or_refuse` remains as defense-in-depth for workers. The rule
   order in `check_mutation` is otherwise unchanged. Unit test: a fifo under
   a monkeypatched pseudo root (and any real special file the host offers)
   reports `special_file`, not `protected_path`; existing pseudo tests stay
   green.
7. **D2 — validate at the facade entry, add the status to both enums.**
   `inspect_package` and `get_dependencies` validate through
   `is_valid_atom` before touching `portdb`; `InspectionStatus` and
   `DependencyStatus` gain `INVALID_ATOM = "invalid_atom"`; the reason names
   the accepted forms (the manual prompts already phrase it that way). The
   `docs/query-conventions.md` carve-out ("not retroactively widened") is
   deleted with this change. Accepted forms keep resolving exactly as today;
   forms `Atom` rejects can no longer masquerade as `package_not_found`.
8. **D4 — explicit `chown(0, 0)`, EPERM falls back to inherited ownership.**
   When `owner`/`group` are omitted, `create_path` attempts
   `os.chown(target, 0, 0)` inside the existing atomic-write path. A
   non-root development daemon gets `PermissionError`/`EPERM` and keeps the
   inherited ownership (debug log); production (root systemd) always lands
   `root:root`, making the spec's SHALL unconditional rather than incidental.
   Alternative considered: refuse creation when the chown is impossible —
   rejected: breaks dev runs and the unit suite, for a case production never
   hits. The test `test_create_default_ownership_is_the_daemon_own` is
   rewritten: capture the attempted `chown` (monkeypatch) and assert the
   `(path, 0, 0)` call plus the EPERM fallback outcome.
9. **D5 — enumerate all IPv4 addresses; mechanism verified on the target
   host first.** The decision (plural addresses, per spec and owner) is
   fixed; the stdlib mechanism is not yet proven here: on this development
   shell `SIOCGIFCONF` returned 0 bytes (via both `fcntl.ioctl` and ctypes)
   and a raw `RTM_GETADDR` netlink dump got no response within 5 s, while
   `SIOCGIFADDR` and `socket.if_nameindex()` work — the anomalies smell of
   shell sandboxing, but they are unconfirmed. First task step: run both
   candidates on the target host (QEMU or the real host); wire whichever
   enumerates correctly (netlink `RTM_GETADDR` preferred — one dump covers
   v4+v6 and needs no per-interface ioctl loop; `SIOCGIFCONF` the fallback).
   Unit tests mock the socket/ioctl layer (two addresses on one interface →
   both reported); the QEMU integration test asserts `lo`'s 127.0.0.1
   appears. If neither mechanism works on the target host, stop and escalate
   — the owner's decision would be unimplementable with the stdlib.
10. **D6 — `DEFAULT_MAP_LIMIT = 512`.** Supersedes archived design decision
    9 of `add-package-documentation` (100, "on purpose" for payload size);
    query-conventions' default now applies uniformly, per the owner. Tests
    pinning 100 are updated; the docstring's "smaller than the 512
    convention default on purpose" note goes with it.
11. **Minor A — the label tells the truth.** `host_info.py:278`'s source
    label becomes "portage settings (selected profile)" — the value is the
    resolved leaf (`portage_read.get_selected_profile`), and the spec asks
    every field to identify its source. `test_host_info_os.py:170` is updated
    with it.
12. **Minor B — the cleanup hint lists what is there.** The
    `ALREADY_EXTRACTED` branch contributes its directories to
    `cleanup_hint` (with size and file count), matching the docstring's
    "extracted or already-extracted" promise; a call where everything is
    already extracted still reports `ok` and now carries the hint. The spec
    ("every successful extraction reports the cleanup obligation") is a
    floor, not a ceiling. Alternative considered: fix the docstring only —
    rejected: the hint exists to show the operator what occupies the scratch
    root, and already-extracted directories occupy it too.

## Risks / Trade-offs

- [C2 over-refuses removal of repositories unrelated to an orphaned sync] →
  safe direction (data loss vs a transient refusal); the refusal reason says
  a sync is in flight; self-clears when the orphan dies. PID-file format
  unchanged.
- [C3 skips directory names `catpkgsplit` cannot parse] → such names are not
  valid work directories of the requested package anyway; the `run_output`
  branch (exact) still wins when a run is tracked.
- [D4's EPERM fallback means dev runs never produce `root:root`] →
  production is the contract; the fallback is debug-logged and the rewritten
  test pins both branches.
- [D5's mechanism is unproven in this shell] → verification on the target
  host is the first task step, with an explicit stop-and-escalate branch;
  the unit layer mocks the mechanism, so the rest of the change is not
  blocked on it.
- [D2 widens what the older tools accept] → `is_valid_atom` accepts exactly
  the query-conventions subset the spec already governs; forms that resolve
  differently than before are only the ones the spec says must be refused.
- [Prompt text drift] → D1/D2/D6/C1 change response contracts; the review
  task (config rules.tasks) walks the affected group files.

## Migration Plan

Pure code convergence; no config, state, or format changes. Rollback is
`git revert` per fix — each fix is an independent task with its own tests.

## Open Questions

None — the D5 mechanism choice is gated by an explicit on-host verification
step inside its task, not deferred.