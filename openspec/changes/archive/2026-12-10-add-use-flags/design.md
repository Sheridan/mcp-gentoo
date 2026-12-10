# Design

## Context

The server already runs two read cores behind the typed Portage facade
(`portage_read.py`: inspection and dependencies), with handler modules
(`package_info.py`, `package_dependencies.py`) registering tools in
`build_server`, and every Portage access serialized on `_PORTAGE_LOCK`
(trap 7). The proposal's Impact section carries the verified host facts this
design rests on; the specs (`use-flags`, `query-conventions`) carry the
behavior contract. Constraints that shape the approach: Portage keeps no
reverse IUSE index and loads no USE descriptions; a full-tree scan measures
~157 s cold / ~8 s warm on the network-backed tree; eight packages raise
`PortageKeyError` from `aux_get`; the MCP SDK is the official `mcp>=2.3,<3`
(ADR 0005); `test_portage_boundary.py` fails when any shipped module outside
`portage_read.py` imports `portage`.

## Goals / Non-Goals

**Goals:**

- Four flag-centric tools following the established facade/handler pattern.
- Honest, complete output: fault-tolerant scans, explicit unreadable entries,
  identified sources, pagination instead of silent caps (the nothing-hidden
  principle).
- Daemon-friendly long-running operation handling: startup warm-up, progress
  notifications, cancellation, suppressed metadata-phase noise.

**Non-Goals:**

- Caching or indexing of scan results (future, contract-invisible — see
  decision 1).
- Early-stop scanning (breaks exact totals and all-versions granularity).
- Retroactive changes to existing tools: their `category/package` contract and
  their `PortageKeyError` propagation are handled in a separate follow-up
  change.
- Implicit-IUSE computation (profile-derived flags such as `abi_x86_32`);
  declared IUSE only — a recorded data boundary, not a hiding.
- `use.local.desc` as a description source.
- Any write operation.

## Decisions

1. **Per-call full scan + startup warm-up.** Every heavy call performs a fresh
   full-tree scan; a background thread at daemon start pre-reads the md5-cache
   and metadata.xml files (plain I/O, outside `_PORTAGE_LOCK`) so real requests
   hit a warm page cache (~8 s instead of ~157 s cold). Evidence: measured
   157.3 s cold / ~8 s warm for the IUSE scan; the warm re-read is fast because
   the page cache is OS-level and survives process restarts; warming through
   `aux_get` would instead hold the lock for minutes and block every request.
   Alternatives: in-process scan index (fast after first call, but staleness
   after syncs, server state, and invalidation semantics); async batching via
   `async_aux_get` (portage internals, needs its own spike); early-stop at cap
   (breaks exact `total` and the all-versions granularity). The contract
   (“reports the tree as of its call”) does not promise freshness beyond that,
   so a cached index or batching can replace the scan later **without any spec
   or client change**. This decision is load-bearing for the daemon
   architecture → ADR 0008.

2. **Fault-tolerant scan: `PortageKeyError` becomes an `unreadable` entry,
   never a failed call.** Evidence: eight tree packages (stale overlays) raise
   `PortageKeyError` because their md5-cache entry is invalid and sourcing the
   ebuild fails in an eclass; `_broken_ebuilds` is per-instance, so the
   metadata-phase fallback cost recurs on every fresh `portdbapi`. The scan
   catches the error per CPV, records the package with a reason, and continues.
   A package with an unreadable version never earns an “all versions” claim —
   honesty over convenience (spec: unreadable packages are reported, never
   skipped silently). Alternative: propagate the exception (rejected: one
   broken overlay ebuild would take down every list query).

3. **The USE-flag core extends `portage_read.py` as a third core section.**
   The builders/testable-core split stays: Portage entry points are bound in
   builders, the scan/merge logic takes injected handles and imports no
   `portage`. Evidence: ADR 0003 says “adapter layer” and the boundary test
   currently hardcodes the single file; `add-package-info` and
   `add-package-dependencies` both extended this module rather than forking
   it. Alternative: a sibling facade module — permissible under the ADR's
   “layer” wording but requires updating the audited boundary test and the
   module's “only module” story; deferred until the module proves unwieldy.
   Pure-Python convention helpers (regex compilation, pagination arithmetic)
   are not Portage access and live in the handler module.

4. **Three-tier descriptions with two sources.** Tiers 1–2 (global and
   per-repository) come from `profiles/use.desc` and `profiles/desc/*.desc`
   merged across **all** configured repositories (only 3 of 14 repos carry
   `use.desc`; disagreement between them produces per-repository entries).
   Tier 3 (per-package) comes from a full scan of package `metadata.xml`
   files via `portage.xml.metadata.parse_metadata_use` (public API; handles
   multiple `<use>` elements, language ordering, and `restrict`). Every
   package with its own description is listed, without comparing texts to the
   other tiers (user decision). The package tier returns in full — no
   pagination: measured at most ~36 packages carry a description for a common
   flag. Alternative: `use.local.desc` (instant, but a deprecated GLEP 56
   egencache mirror, absent in 4 of 9 checked repos); PORTDIR-only reading
   (the equery approach — misses overlay flags; user wants all repositories).

5. **`get_use_flag_info` runs both scans and reports honest statuses.**
   `flag_not_found` requires knowing tree IUSE — without the scan, 4,908
   documented-nowhere tree flags would be falsely reported absent (user
   decision: “not in desc, not in xml, not in iuse — the flag does not
   exist”). A flag present only in the host USE setting gets its own
   `used_but_not_found` status instead of a contradictory
   `flag_not_found` + `enabled_on_host: true`. The IUSE scan (Portage, locked)
   and the metadata.xml scan (plain I/O) are independent and may run
   concurrently; the two scans share no data, so total time is a max, not a
   sum, when concurrency is safe (see risk on `parse_metadata_use`
   thread-safety). Alternatives: never-claim-not-found (rejected: user wants
   the status); sources-only not-found (rejected: dishonest for tree-only
   flags).

6. **Reference detection is a token scan of raw dependency strings.** Portage
   exports no conditional enumerator — `use_reduce` evaluates conditionals
   against host USE instead of listing them, and `get_required_use_flags` is
   for REQUIRED_USE. The scan reads one `aux_get` per CPV with six keys
   (IUSE + all five dep types — one metadata-file read covers both
   dimensions) and detects `flag?` conditional tokens and `flag` tokens inside
   `[...]` USE-dependencies with any modifier (`+`, `-`, `?`). In dependency
   grammar `?` occurs only in conditionals, so token scanning with name-bound
   guards has no realistic false positives; nested conditionals and OR groups
   are caught because detection is positional. Spike: pin the grammar edges
   (nesting, `||` groups, modifier forms) in unit tests. Alternative:
   diffing `use_reduce` runs with `uselist=[]` vs `[flag]` (rejected: misses
   conditionals nested behind disabled flags).

7. **One unified paginated list with `declared`/`referenced` markers.** Two
   sections (`declaring`/`referencing`) would need two independent offsets —
   an awkward contract; one list with per-entry markers paginates cleanly with
   a single offset. Each entry states, per dimension, whether every version
   satisfies it or exactly which versions do — the two dimensions' version
   sets can differ, so they are reported separately. The manner of a
   reference is not reported (user decision: the tool answers “depends on the
   flag”, not “depends on it this way”).

8. **Duplicate CPVs resolve to one entry with the winning repository's data
   and name.** Evidence: 211 duplicated CPVs across the 14 configured repos.
   `aux_get` resolves the winning repo automatically; the repository name per
   entry comes from `findname2`'s location (call verified in porttree source;
   exact wiring settled in implementation). Alternative: per-repository
   entries (rejected: “packages”, not “copies of packages”, is the unit the
   tool reports).

9. **Granularity: all versions → an “all” marker; some versions → the
   explicit list.** The scan covers every CPV, groups by CP, and decides per
   dimension. An unreadable version blocks the “all” claim (decision 2). The
   JSON shape of the field (sentinel string vs boolean + list) is an
   implementation detail — the spec pins behavior, not field names.

10. **Pagination: `offset`/`limit`, default limit 512, offset ≥ 0, no hard
    maximum, `total`, deterministic sort** (user decisions). Every page is a
    full re-scan (~8 s warm, serialized on the lock) — accepted for a
    debugging daemon; filter-first is the normal client path and pagination is
    the completeness guarantee. Pages are stable for an unchanged tree; there
    is no cross-page snapshot consistency (the tree may sync between calls) —
    documented, not hidden. Alternatives: cap+truncated (rejected: the user
    requires complete information); cursor caching (future, contract-
    invisible); polling/async tasks (rejected: overkill for a LAN debugging
    daemon where callers wait).

11. **Progress notifications are a global convention.** Long-running tools
    emit progress when the request carries a progress token (spec:
    query-conventions). Spike findings (SDK 2.3.0): a tool handler receives
    the request `Context` by declaring a parameter annotated `Context` — the
    SDK injects it (`find_context_parameter`) and keeps it out of the tool's
    JSON schema. `ctx.report_progress(progress, total, message)` is a no-op
    when the client requested no progress — exactly the spec's two-client
    behaviour. But `report_progress` is async, and sync handlers run on
    `anyio.to_thread.run_sync` worker threads where it cannot be awaited:
    the scanning tools therefore become **async handlers** that offload the
    blocking scan to a worker thread, bridging progress from the scan back to
    the session (`anyio.from_thread.run` inside a progress hook the scan
    core calls periodically — the hook is optional and injected, so unit
    tests exercise the scan without any portal).

12. **Warm-up details.** A daemon thread started at server start: the facade
    exposes the configured repository paths (brief Portage access under the
    lock at startup, before requests compete), then the thread plain-reads
    every md5-cache file and metadata.xml (best-effort: missing files are
    skipped — most overlays have no md5-cache at all). All logging to stderr
    (ADR 0002); warm-up failure is logged and never fatal — the server serves
    regardless. Requests arriving mid-warm-up proceed normally (the page cache
    only helps).

13. **Cancellation.** Handlers wrap scans so a cancelled request (client
    timeout) aborts the work and releases `_PORTAGE_LOCK` instead of running
    to completion for a dead client. Spike findings (SDK 2.3.0): the
    Streamable HTTP transport watches the client connection and cancels its
    `anyio.CancelScope` on disconnect (`watch_disconnect`). Cancelling the
    scope must raise `CancelledError` at the `to_thread` await point — and
    the anyio **default does not**: with `abandon_on_cancel=False` (the
    default) the await defers cancellation until the worker thread finishes
    naturally, which can be minutes. The scan therefore runs with
    `abandon_on_cancel=True`: the await raises immediately, the handler
    requests the cooperative abort, and the scan — which polls
    `should_abort` every 500 records — unwinds and releases the lock within
    about a poll interval. The mechanism is transport-level; no
    `tools/cancel` handling is needed for the disconnect case.

14. **Metadata-phase noise: investigated, bounded noise accepted.** The
    broken-ebuild fallback prints one red ERROR block per package per fresh
    `portdbapi` instance (four observed). Spike: the blocks come from the elog
    echo module, which hardcodes `EOutput()` — its `quiet` flag is not wired
    into the metadata-phase path, and a `sys.stderr` swap does not capture the
    output (it reaches the fd regardless). There is no clean suppression
    toggle short of monkeypatching portage internals or an fd-level redirect
    that would also swallow the daemon's own logs. Decision: accept the
    bounded noise (≈ one block per broken ebuild per scan call), document it
    in `docs/portage-api-traps.md` as an operational characteristic, and
    revisit only if production logs show it hurting.

15. **Testing strategy.** Unit tests run entirely on fakes — including broken
    ebuilds (a real broken ebuild cannot be a fixture; it is environment
    state). Integration tests make a small number of full-scan calls against
    the real tree at measured warm cost (IUSE scan ~8 s; metadata.xml scan
    ~20–30 s warm) and mirror the existing read-only guarantees (installed
    database unchanged, no lock held). The curated list (`tests/packages_for_tests`)
    is extended only if a needed flag shape is uncovered, per
    `docs/test-packages.md`.

## Risks / Trade-offs

- [Cold scan (~157 s) may exceed some MCP client timeouts] → warm-up makes
  the steady state ~8 s; the escalation ladder if real timeouts appear is
  progress notifications → async batching → cached index, all
  contract-invisible (decision 1).
- [Lock serialization: a running scan blocks every other tool call] →
  accepted for a debugging daemon; warm-up bounds the worst case; future
  cursor caching would bound it further.
- [Per-page re-scan: paging through a 6,875-flag list ≈ 14 scans] → accepted;
  filter-first is the documented normal path (decision 10).
- [Overlays without md5-cache always take the metadata-phase fallback, with
  per-instance repeat cost and bounded log noise] → inherent to those repos;
  fault tolerance keeps results correct; the noise is accepted and documented
  (decisions 2, 14).
- [`parse_metadata_use` thread-safety unverified] → spike before parallel
  XML scanning; fallback is a sequential scan under the lock (decision 5).
- [SDK progress/cancellation ergonomics] → resolved by the task-1 spike
  (decisions 11, 13): `Context` injection + `report_progress` no-op without a
  token; cancellation via transport scope needs a cooperative abort flag
  because worker threads are not cancellable.
- [Token-scan grammar edges (nesting, OR groups, modifier forms)] → unit
  tests pin the edges; detection is positional, so the realistic failure mode
  is over- not under-detection, reviewed in tests (decision 6).
- [No cross-page snapshot consistency] → documented; the debugging use case
  tolerates it (decision 10).
- [Integration suite grows by roughly a minute of warm full-scan time] →
  accepted; the number of full-scan integration calls is kept minimal
  (decision 15).

## Migration Plan

Additive change: no data migration, no configuration change. Deployment is a
daemon restart (warm-up runs at start; requests arriving before warm-up
completes are served normally, just slower). Rollback is a revert — the
change leaves no persistent state.

## Open Questions

- The JSON shape of the per-dimension versions field (sentinel vs
  boolean + list) — an implementation detail; the spec pins behavior, not
  field names.
- The exact token-scan grammar for modifier edge cases — settled by the
  task-1 spike; the spec's “with any modifier” already covers the outcome.
