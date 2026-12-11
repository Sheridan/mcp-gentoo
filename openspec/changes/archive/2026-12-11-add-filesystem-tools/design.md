# Design

## Context

See proposal.md — Why. The current state that shapes the approach:

- The server has ten capabilities, read-centric plus two write capabilities:
  package sets edit their files directly (ADR 0009) and repositories edit
  `repos.conf` directly while sync runs `emerge` (ADR 0010). Both write
  capabilities go through tempfile + `os.replace` and treat direct file edits
  as a sanctioned boundary for configuration data.
- The sync machinery (`sync_state.is_syncing`, the `guard_during_sync`
  decorator) already provides a cross-cutting refusal predicate with a
  shared status; the filesystem tools reuse it instead of adding state.
- The configuration loader is strict: unknown sections and keys fail startup
  (`config.py`). The new `[protected_paths]` section follows that style.
- The shipped systemd unit carries a sandbox (`ProtectSystem=strict`, empty
  `CapabilityBoundingSet`, `PrivateTmp`) recorded as design decision 6 of
  `mcp-server-base`. This change removes it entirely (decision 12).
- Constraints: standard library only (no new dependencies); `emerge` is the
  only sanctioned subprocess (ADR 0003); logging goes to stderr (ADR 0002);
  unit tests stay independent of Gentoo and Portage.

## Goals / Non-Goals

**Goals:**

- The thirteen tools and the protection model exactly as the two new specs
  and the `query-conventions` delta define them.
- Two write paths — atomic on real filesystems, in-place on procfs/sysfs —
  selected from the kernel's own mount table.
- A single shared protection check that every mutation tool applies before
  touching the filesystem.
- Removal of the unit sandbox, recorded in ADR 0013 with a hardening plan.

**Non-Goals:**

- Re-hardening the unit — a follow-up once the tool surface is observed in
  use (the user's explicit sequence).
- Portage-aware semantic tools for `/etc/portage` (make.conf, package.use
  editing) — future changes may build on these primitives.
- Compare-and-swap concurrency control (`expected_mtime`/hash) — deferred to
  a separate change; atomic replace prevents corruption here, not lost
  updates against a concurrent admin edit.
- Search cancellation and search-job persistence across restarts.
- Pattern parameters on mutation tools — mutations take concrete paths; bulk
  operations go search-then-act. (Considered: regex-targeted delete/copy —
  rejected to keep the mutation surface small and the protection audit
  tractable.)
- Creating special files (mknod/mkfifo), backups, undo.

## Decisions

1. **Pure Python, no subprocess.** Diffs come from `difflib.unified_diff`;
   mount points are parsed from `/proc/self/mountinfo`; everything else is
   `os`, `shutil`, `pathlib`, `re`, `pwd`, `grp`, `threading`. Evidence:
   ADR 0003 sanctions `emerge` as the only subprocess, and ADR 0010 rejected
   unsanctioned boundaries on principle; shelling out to `diff` or `findmnt`
   would add both a boundary violation and a runtime dependency for what the
   standard library already does. Alternatives rejected: subprocess `diff`
   (boundary, dependency), `findmnt` (same), third-party regex engine (see
   decision 4).

2. **Two write paths, selected by mount type.** Real filesystems: write a
   tempfile **in the target directory**, fsync it, re-apply the original
   file's owner and mode to it (a new inode loses them), then `os.replace`
   — the atomic path ADR 0009/0010 already sanctioned. Same-directory temp
   avoids EXDEV and works under any `PrivateTmp` posture. Procfs and sysfs do
   not support rename-over, so edits there take an in-place open-and-write
   path; the mount type comes from `/proc/self/mountinfo` (the same data the
   list-mounts tool exposes). Verified on the target host (Gentoo 2.18,
   2026-12-11, as root): (a) rename-over a `/proc/sys/kernel/*` file fails
   with **EXDEV (18)**, "Invalid cross-device link" — the same errno a real
   cross-device rename produces, which is why the mount table, not the
   errno, decides the write path; (b) in-place open-and-write on the same
   file round-trips the value with the value unchanged; (c) reading
   `/proc/kmsg` blocks indefinitely (a bounded reader had to be killed);
   (d) sysctl files report `st_size = 0`. Consequences accepted: procfs/sysfs writes are
   not atomic (a crash mid-write can leave a partial sysctl value — the
   kernel validates most of them), and `os.replace` breaks hard links on
   real filesystems. Alternatives rejected: always-replace (fails on procfs),
   always-in-place (non-atomic where atomicity is achievable).

3. **Blocking file I/O runs off the event loop.** Tool handlers that read or
   write files run the I/O in a worker (`asyncio.to_thread` or a job thread)
   so a slow or blocking read cannot stall the single uvicorn worker. The
   bounded-read helper used by search and read tools turns a blocking path
   (`/proc/kmsg` and friends) into a `read_timeout` result instead of a hung
   daemon. Alternatives rejected: signal-based timers (deliverable only on
   the main thread, which the event loop owns).

4. **Protection matching: anchored regex over paths and ancestors, with a
   descendant walk for recursive operations.** A pattern protects a path when
   it `fullmatch`es the path or any of its ancestor directories; matching is
   case-sensitive. Evidence and rationale: the user chose regex over shell
   wildcards for expressiveness; anchoring avoids the prefix trap (`/etc/portage`
   must not protect `/etc/portage-backup`, and `/etc/passwd` must not protect
   `/etc/passwd-backup`); the ancestor rule gives subtree protection from a
   plain directory entry without globstar syntax. Recursive mutations walk
   descendants — without following symlinked directories — and refuse the
   whole operation, naming the violating descendants, so the caller can act
   on unprotected entries individually (the user's explicit flow). Both the
   literal and the symlink-resolved form of a target are checked, closing the
   escape where an unprotected path resolves into a protected area.
   Alternatives rejected: fnmatch globs (less expressive, rejected by the
   user), unanchored matching (over-protective and surprising), inode-based
   tracking (out of scope — protection guards paths, not files).

5. **ReDoS: bounded patterns, no engine timeout.** The standard `re` has no
   matching timeout; a pathological pattern (`(a+)+$`) could hang a worker.
   Mitigations: a documented pattern-length cap applied to configuration
   entries at startup and to tool parameters at call time (over-long is an
   `invalid_pattern`), and startup compilation of every configured entry so a
   bad pattern is a startup failure, not a runtime surprise. The residual
   risk is accepted and documented: the server is a token-authenticated
   loopback admin tool whose client is an LLM the administrator chose.
   Alternatives rejected: a timeout-capable regex engine (`re2` and friends)
   — new dependency, against the no-new-deps constraint.

6. **Built-in minimum is hard-coded; configuration only adds.** `/boot`,
   `/etc/passwd`, `/etc/shadow`, `/etc/group`, `/etc/gshadow` are always in
   effect and cannot be removed through `[protected_paths]`; the effective
   set is the union of built-ins and configured patterns. Rationale: with the
   unit sandbox removed (decision 12), configuration is the only filesystem
   guard left, and an empty default would mean "everything writable". The
   user will extend the list later if needed. Alternatives rejected:
   config-only protection (empty default is unsafe), default-on-config
   (an admin could delete the entries and silently unlock the built-ins).

7. **Hard-coded rules are protection entries in spirit, code in fact.**
   Three rules live in code, refuse with `protected_path`, and name their
   rule in the reason: `/` is listing-only (mutations targeting `/` or
   creating entries directly under it are refused); the loaded configuration
   file refuses delete and rename (edit, chmod, chown stay under the ordinary
   rules — the user's explicit scope; the config is read at startup, so a
   runtime edit has no effect before the next restart); mutations under
   `/proc`, `/sys`, `/dev` are limited to regular text files under
   `/proc/sys/` and `/sys/` (the kernel-tunable surface the user wants
   editable), while reads, listing, and search stay available everywhere.
   Special files (fifo, socket, device node) refuse mutations and content
   reads with `special_file` in every tool, which also covers `/dev` device
   nodes.

8. **One shared check, applied before any mutation.** The protection model
   is a single module-level predicate every mutation tool calls first — the
   pattern `guard_during_sync` established for the sync refusal. Checks run
   as pre-flight (protection, special-file, existence, overwrite flag) so
   failures are classified statuses, never tracebacks or half-applied
   operations; a refused operation mutates nothing (whole-operation
   refusal).

9. **Statuses: one enum, errno mapped, reasons always.** The filesystem
   status set is fixed by the spec (protected_path, not_found,
   target_exists, not_empty_directory, not_a_directory, is_binary,
   invalid_encoding, invalid_pattern, invalid_path, invalid_owner,
   invalid_mode, special_file, read_timeout, file_too_large, no_match,
   ambiguous_match, read_only_fs, permission_denied, io_error) plus the
   shared `sync_in_progress`. OS errnos map onto it (EROFS → read_only_fs,
   EACCES/EPERM → permission_denied, ENOENT → not_found, EEXIST →
   target_exists, ENOTEMPTY → not_empty_directory, ENOTDIR → not_a_directory;
   everything else → io_error with the OS message). `invalid_pattern` is the
   existing query-conventions status, reused — search-string and path-pattern
   parameters keep its grammar: case-sensitive, unanchored, compiled per
   call. Protection entries are the one anchored exception, by decision 4.

10. **Search: in-memory job tracker, unbounded concurrency, honest
    results.** Each launch spawns a worker thread tracked by `search_id` →
    {state, progress, matches, errors}; several searches run concurrently —
    the user's explicit decision, so there is no `search_in_progress`
    serialization and no job-count cap (resource responsibility sits with
    the token-authenticated client). Stored matches have a documented memory
    cap; exceeding it reports truncation with the count reached — explicit,
    never silent (query-conventions). Per-file problems (unreadable, binary,
    non-UTF-8, blocking, special) are listed with reasons. Jobs die with the
    daemon — no PID file, because unlike `emerge --sync` there is no orphaned
    process to detect; a poll after restart reports `not_found`. No
    cancellation, following the sync precedent ("syncs are never aborted").
    Alternatives rejected: serialized single search (the sync model — user
    rejected), persistent job store (overkill for an admin tool).

11. **Search semantics follow the existing conventions exactly.** Roots are
    one or more absolute paths, files or directories (a file root makes
    per-file grep a search with one root — there is no separate grep tool);
    the walk does not follow symlinked directories; the name pattern matches
    the full path; the content pattern matches line by line; an empty content
    pattern reads no content at all. Binary detection is NUL-in-first-chunk,
    not `st_size` — procfs sizes lie (sysctl files report 0, `/proc/kcore`
    reports enormous sizes), and the user decided size tracking is not
    needed. Decoding is strict UTF-8; failures skip the file with a reason
    rather than failing the job.

12. **The unit sandbox is removed entirely.** `ProtectSystem=strict`, the
    empty `CapabilityBoundingSet`, and `PrivateTmp` all go; `User=root`,
    `Restart`, and the stderr-logging comments stay, and the comments are
    rewritten to say what is true. This reverses the sandbox decision
    recorded for `mcp-server-base`; the removal and the hardening plan
    (re-add restrictions from observed usage once the surface is complete)
    are recorded in ADR 0013, written as a task following the ADR 0010
    pattern. Evidence for the decision: the user's — the tools must be able
    to do what they need now, and exact restrictions are better derived from
    real usage than guessed. The interim guards are the protection model,
    the hard-coded rules, loopback-only binding, and the token.

13. **Edit: one tool, two exclusive modes, exactly-once replacements.**
    `content` (full replacement) or an ordered `replacements` list of exact
    `old`/`new` strings — the user asked for both mechanisms; one tool with
    exclusive modes keeps the surface small. Each `old` must match exactly
    once against the content as modified by preceding replacements: zero
    matches is `no_match`, several is `ambiguous_match`, both without
    writing. A no-op edit returns an empty diff without rewriting. The diff
    is `difflib.unified_diff` output with the paths as file labels; a diff
    over the documented cap is returned truncated with a flag and the total
    line count. Edit inherits the full-read size limit — an edit cannot
    express a replacement in a file too large to read. Alternatives
    rejected: two separate tools (surface cost), regex replacements (out of
    scope — exact strings only).

14. **Reads and limits are explicit, never silent.** `read_file` has four
    modes — full, head, tail (lines, default 20), and range: a middle chunk
    starting at a 1-based `start_line` for `lines` lines. The range scan
    counts newlines forward from the start under the range scan cap — the
    operator's `[read_limits].range_scan_max_bytes`, defaulting to 64 MiB
    and validated at startup in the loader's strict style; it is the only
    cap the configuration exposes. The scan reads the chunk bounded like
    head and reports the chunk's coordinates — `first_line`, `last_line`,
    `more_before` — beside the usual `lines_returned`/`more_exists`; a range
    start past the scan cap reports `file_too_large` with the reason, a start
    past EOF returns empty lines with the file's line count in the note. A
    full read above the documented size limit reports `file_too_large` with
    the size and points at head/tail; over-long lines come back truncated
    with a flag; blocking reads report `read_timeout`. The remaining cap
    values (full-read limit, per-line cap, diff cap, search memory cap,
    pattern-length cap) are documented implementation constants, tunable
    without changing behavior contracts.

15. **Sync guard is path-scoped.** The refusal predicate is
    `is_syncing AND target under repos_base` (the configured repository
    location, already in `ServerConfig`) for mutations and search launches;
    a running search is never aborted mid-walk and may report an
    inconsistent view — the documented limitation mirroring the manual
    admin-sync precedent. Rationale: an `/etc/portage` edit does not conflict
    with a sync; a whole-server freeze would be needless friction.
    Alternative rejected: refuse all mutations during any sync (simpler,
    friction without safety gain).

16. **Symlink policy is per operation class, POSIX-like.** stat and read
    follow links; list shows links as entries; delete and rename act on the
    link itself, leaving targets intact; copy resolves single-file links to
    their content and preserves directory symlinks as links while recursing
    (no cycles, no escapes); chown and chmod act on the target (Linux has no
    lchmod). Protection checks both literal and resolved forms (decision 4).

17. **Defaults are explicit and umask-independent.** create defaults to
    root:root with mode 0644 (files) / 0755 (directories) — the user's
    "owner writes, others read" — applied with explicit chmod/chown calls so
    the result never depends on the daemon's umask; intermediate directories
    keep the default directory mode. Overwrite flags default to false
    (refuse with `target_exists`). Path arguments must be absolute — the
    daemon's working directory is not a meaningful base. A cross-filesystem
    move falls back to copy-then-delete and reports that it was not atomic.

18. **Tool surface and naming.** Thirteen tools in the existing snake_case
    style: `stat_path`, `list_directory`, `read_file`, `edit_file`,
    `create_path`, `delete_path`, `rename_path`, `copy_path`, `chown_path`,
    `chmod_path`, `search_files`, `search_status`, `list_mounts`. Mutation
    tools carry the destructive MCP annotation and read tools the read-only
    annotation (SDK 2.x `ToolAnnotations`); existing tools keep their current
    shape — adding annotations there is a separate cleanup. Module layout
    follows the flat `src/mcp_gentoo/` convention: a protection module
    (decision 4's predicate, built-ins, hard-coded rules), a file-ops module
    (handlers, the two write paths, statuses), and a search module (the job
    tracker); the exact split may shift during implementation.

19. **Mutations are audited to stderr.** Every mutation tool logs path,
    operation, and outcome (success or failure status); search job lifecycle
    logs at INFO. The diff an edit returns is transient — the journal is the
    record of what changed (ADR 0002 mechanism, not restated here).

20. **Configuration shape.** `[protected_paths]` section with a `patterns`
    key: an array of non-empty, case-sensitive regex strings within the
    length cap, compiled at startup — an uncompilable entry, a wrong type, or
    an over-long pattern fails startup with an error naming the entry, in
    the loader's existing strict style. The section is optional; absent means
    built-ins only. Documented in `deployment/config.example.toml` (whose
    header promises every key is documented) and `docs/deployment.md`.

21. **`.`/`..` path components are refused, never collapsed.** Every path
    argument in every tool passes one validator, and a path carrying a `.`
    or `..` component is refused `invalid_path` with a reason — before any
    normalization. The previous shape (collapse silently via `normpath`)
    hides the trick: `/var/lib/../../etc/passwd` arrives as `/etc/passwd`,
    and neither the caller nor the guard ever sees what was asked for.
    Refusing makes every crafted path visible at the door; the trailing-slash
    and double-slash collapsing stays, because those carry no traversal
    intent. Traversal defenses that resolve components (`realpath` walks)
    are unnecessary once the textual form is refused — there is nothing left
    to resolve. Alternative rejected: per-tool strictness (delete-only) —
    the same trick applies to create, rename, and copy, and one validator
    is the one place to enforce it.

22. **Deletion is literal-path-only, with resolved transparency — no
    scope.** `delete_path` accepts exactly one literal absolute path: no
    glob or regex expansion exists anywhere in the deletion path, so
    pattern deletion is impossible by construction; a pattern-like string
    names one literal file, and a `not_found` on a path carrying `*`, `?`,
    or `[` says so in its reason, because the confusion it causes is the
    LLM's most likely error. Existence is the OS's verdict (`not_found`
    from `unlink`/`rmdir`), never a separate pre-check that would add a
    TOCTOU window without changing the outcome. Symlinked components —
    the one escape left after decision 21 — are met with transparency,
    not containment: every delete response carries `resolved`, the target's
    `realpath` at operation time, and the audit journal records it too, so
    a caller sees `/tmp/link-to-etc/passwd` landing on `/etc/passwd`
    before it happens. The protection model already refuses deletes whose
    *resolved* form hits a protected pattern or ancestor (decision 4), so
    transparency covers only unprotected destinations. Two alternatives
    rejected: a configured allow-list scope — containment without a
    boundary is impossible, and the boundary is policy the operator did
    not ask for; refusing any path with a symlinked component — Gentoo is
    built on usr-merge (`/bin -> usr/bin`), which would make most system
    paths undeletable. Residual risk, documented: a TOCTOU swap by an
    attacker with write access to a parent directory mid-operation —
    component-per-component `O_NOFOLLOW` resolution is the hardening path,
    not v1.

## Risks / Trade-offs

- [Sandbox removed: root daemon with full filesystem write access] →
  ADR 0013 records the removal and the hardening plan; interim guards are
  the protection model, the hard-coded rules, loopback-only binding, and the
  token; hardening follows once usage is observed.
- [ReDoS from a pathological pattern] → length cap at startup and call time,
  startup compilation; residual risk accepted for a token-authenticated
  loopback admin tool (decision 5).
- [Unbounded concurrent searches] → client resource responsibility; the
  per-job memory cap bounds each job's storage; truncation is reported, not
  silent.
- [Procfs/sysfs writes are not atomic] → in-place write path; a crash
  mid-write can leave a partial sysctl value; the kernel validates most
  sysctls; documented.
- [os.replace breaks hard links] → documented limitation; rare in
  administrative files.
- [Lost updates against a concurrent admin edit] → no CAS in this change
  (non-goal); atomic replace prevents corruption, not clobbering.
- [Search jobs die with the daemon] → a poll after restart reports
  `not_found`; documented, no PID file needed (no orphaned process).
- [Protection is path-based, not inode-based] → copying a protected file to
  an unprotected location is allowed (reads are allowed); protection guards
  paths, not confidentiality; documented.
- [Huge files cannot be read in full or edited in one call] →
  `file_too_large` with size; head/tail and content search cover inspection.
- [No search cancellation] → a long walk runs to completion; the sync
  precedent.
- [Rollback hazard: the strict loader rejects unknown sections] → rolling
  the server binary back while `[protected_paths]` is configured fails
  startup; rollback must remove the section or keep the new binary.

## Migration Plan

- Configuration: the new section is optional — an absent `[protected_paths]`
  yields the built-in minimum only. No migration step for existing
  deployments; administrators add patterns to harden.
- Unit: the shipped unit file is replaced; a host that already deployed
  keeps running its old unit until the package is updated. Rollback is
  re-applying the old unit.
- Server rollback: remove `[protected_paths]` from the configuration or
  keep the new binary (see risks).

## Open Questions

- The exact cap values (full-read limit, per-line cap, diff cap, search
  memory cap, pattern-length cap) — implementation constants, tunable
  without changing the specs.
- Whether the built-in minimum grows (e.g. `/etc/ssh`, `/root/.ssh`) —
  deferred by the user's "expand later" decision.
- Compare-and-swap (`expected_mtime`) for edits — deferred to a separate
  change; the specs do not depend on it.