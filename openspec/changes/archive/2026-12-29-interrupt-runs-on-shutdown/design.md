# Design

## Context

See proposal.md — Why. The state this design builds on, verified during
exploration:

- The shutdown drain (ADR 0029, `shutdown_drain.py`) already: ends open GET
  streams on the signal, rejects new `/mcp` work with `503`, and lets uvicorn's
  connection wait cover in-flight tool calls — an idle server exits at once, a
  busy one when its last call delivered. `DrainServer.handle_exit` defers the
  drain request onto the loop; the module deliberately imports no run modules.
- A background run lives in three places: the in-memory slot
  (`install_state._idle` / `sync_state`), the PID file (`/run/mcp-gentoo/
  install.pid`, sync's PID file likewise), and the session journal — the start
  call's deferred record (`finished` false), finalized by the runner at the
  terminal outcome (install family) or by the first status observation (sync).
- The runner's kill machinery exists and is operator-tool-shaped:
  `cancel_active()` moves the state to `cancelled` and fires a **daemon** kill
  thread (SIGTERM → 5 s grace → SIGKILL of the process group) and returns.
- systemd 261 semantics verified on the host with transient units: with the
  unit's default `KillMode=control-group`, a stop SIGTERMs the whole cgroup
  (the detached `emerge` tree included — `start_new_session` leaves the cgroup)
  and waits for it to empty until `TimeoutStopSec`, then SIGKILLs; a lingering
  child therefore delays the stop. `KillMode=process` would return as soon as
  the main process exits and leave children running — unnecessary here.
- MCP SDK 2.4.0: `session_journal.finalize_record` is first-finalize-wins and
  accepts closed sessions, so a hook-versus-runner finalization race settles
  safely; session tasks are cancelled at lifespan exit.
- Pretend runs carry no journal record (`install_state.journal` is `None`);
  `sync_status`'s vocabulary is `idle/running/completed/failed` (no
  `cancelled`/`orphaned`); the run-status tools' idle path reports "no run
  since daemon start" without consulting the journal.

## Goals / Non-Goals

**Goals:**

- A controlled stop interrupts a tracked run cleanly: the journal carries the
  interruption, the process group is dead before the process exits, and the
  stop returns in seconds — the 90 s cap (ADR 0029) stays untouched and the
  unit stays unchanged.
- The interruption is discoverable after the restart by every kind of client:
  the one that remembers its work (status polling) and the one that does not
  (the `start_session` refusal recalls the adopted session).
- The crash path keeps working exactly as today: a daemon that dies without
  running the hook leaves the PID-file orphan detection and the unfinished
  journal record as the signals.

**Non-Goals:**

- No waiting for a run to finish during a stop (the explored-and-rejected
  alternative): the kill grace, not the run's duration, bounds the stop.
- No systemd unit change — no `KillMode`, no `TimeoutStopSec` (verified
  semantics above make the change unnecessary).
- No new tools and no proactive push (MCP logging notifications): the recall
  rides the existing `start_session` refusal, the status truth rides the
  existing status tools.
- No coverage of the non-run background work (warm-up thread, file-search
  jobs): daemon threads die with the process and hold nothing.
- No journal-history backfill: runs interrupted before this change stay
  `finished` false and are not reinterpreted.

## Decisions

### 1. The interrupt runs at the top of the shutdown sequence, injected as a callback

`DrainServer` gains an optional async `interrupt` callback; its `shutdown()`
override requests the drain (idempotent — the signal hook may not have run
yet), awaits the interrupt, and then delegates to uvicorn's `shutdown()`.
`serve()` wires the callback to the new orchestration module; `shutdown_drain`
stays ignorant of run modules, as its import rule requires.

- **Why here:** the journal finalization must land early — a later SIGKILL
  (90 s cap, or a double-SIGINT force quit) must not eat it — while the kill
  wait must not block the loop, because uvicorn's connection wait (in-flight
  tool calls) runs after and needs the loop. Top-of-shutdown ordering gives
  both; in-flight tool calls progress during the kill wait and still deliver.
- **Alternatives:** interrupting after `serve()` returns (too late to bound
  against the cap when in-flight calls stall, and the finalize would race the
  SIGKILL); reaching into the SDK's lifespan (private API, rejected by ADR
  0029's own reasoning).

### 2. A bounded, waitable kill — not `cancel_active()`

The interrupt reuses the kill sequence's shape (SIGTERM the group → 5 s grace →
SIGKILL what is left) but as a version the shutdown can **await to
completion**, running the waits off the event loop (thread offload, as
`cancel_active` already does) with the whole sequence bounded by the grace plus
a short SIGKILL confirmation. `cancel_active()` stays as it is for the operator
tool: fire-and-forget is right there and wrong at shutdown, where a daemon
thread outliving the process is exactly the failure mode.

- **Why:** the interpreter kills daemon threads at exit; a fire-and-forget kill
  at shutdown would leave the group half-signalled and the cgroup non-empty —
  handing the stop back to systemd's 90 s wait. The bounded wait makes the
  cleanup the daemon's own, which is what converges with `control-group`.

### 3. `interrupted` is its own terminal state, recorded and reported as such

`RunOutcome` gains `INTERRUPTED` (sync gains the phase likewise); the start
call's journal record is finalized by the interrupt with an `interrupted`
result carrying the reason ("the service was stopped; the run's process group
was terminated"), the run's identity (kind, targets), and the recovery line
(restart the run — already-merged packages are skipped). The status tools gain
`interrupted` in their vocabulary — never reusing `cancelled`, whose reason
means an operator's `cancel_install`, and never `orphaned`, whose meaning is a
live survivor.

- **Why separate:** the three terminal stories answer different questions —
  who stopped it (operator vs the service's own stop), what survived (nothing
  vs a live process), what to do next (the recovery line is the same, the
  history is not).

### 4. A pointer file carries the interruption across the restart

The interrupt writes a small pointer under the configured data directory
(`<data>/interrupted-runs.json` — usually empty, at most one slot run and one
sync): kind, targets, `(session, record_id)` of the finalized record, and the
interrupted-at time. A status tool's idle path — no in-memory run, no live
orphan pid — reads the pointer, and when it names the tool's kind it reports
`interrupted` from the record (pointer fields alone when the record cannot be
read, so an unwritable journal at stop time degrades to a still-honest report).
A new run claiming the slot (or a sync starting) clears the pointer, so the
report lives exactly until it is superseded — mirroring the in-memory "last run
persists" semantics across restarts.

- **Why a pointer and not a journal scan:** the status tools are polled; an
  idle-path journal scan is O(journal) per poll and grows forever, while the
  pointer is O(1), explicit, and its lifecycle (write at interrupt, clear at
  claim) has one owner each. The journal record stays the full story; the
  pointer is only the lookup.
- **Alternative considered:** scanning sessions newest-first for the last
  interrupted record — no new state, but unbounded read cost on a polled path
  and no place to hang the "superseded" clearing.

### 5. The `start_session` refusal carries a bounded recall digest

On `session_already_active`, the refusal adds a `recall` block built from the
journal: the session's recent recorded calls (last 8 — tool, time, `finished`
flag), the total record count, the last record's identity, and — when the
newest finished record carries an `interrupted` result — that run's story
inline (kind, targets, time, recovery line). Plus the standing guidance:
continue under the session (gated tools already work under the adopted
session) or `close_session` and start fresh; `get_session_record` /
`get_session_meta` carry the full picture.

- **Why the refusal is the trigger:** an active session at `start_session` time
  is the only observable sign that the client lost its context — a client that
  remembers simply keeps working under the adopted session and needs no recall.
- **Why bounded:** the refusal is a pointer, not a replay — 8 entries keep it
  readable inside any client's context; the journal tools are the deep read.
- **Alternative considered:** pushing a logging notification when a client
  connects — proactive, but it needs notification plumbing per connection,
  clients surface notifications inconsistently, and it would fire for clients
  that remember just fine.

### 6. One orchestration module, wired at `serve()`

A new module (e.g. `shutdown_interrupt.py`) owns "interrupt the active runs at
shutdown": read the slot and the sync state, finalize each tracked run's
journal record, write the pointer, run the bounded waitable kill for each live
pid, and log — one INFO record naming what was interrupted and killed (ADR
0018's operational trace), WARNINGs for a journal or pointer write that failed
(the kill proceeds regardless: the host state decision is made, the audit is
best effort). `serve()` passes it to `DrainServer`; the status tools and the
`start_session` refusal read the pointer through the same small module (or the
journal helpers it exposes), keeping one owner of the interrupted-run shape.

### 7. ADR 0039 records the interrupt model and the verified kill semantics

The load-bearing pieces — interrupt-rather-than-wait as the stop model, the
unit staying `control-group` with the verified systemd 261 semantics behind
it, and the pointer's place between journal and status tools — get a short
numbered ADR (`docs/adr/0039-...`), superseding nothing: ADR 0029's drain
semantics and 90 s cap survive untouched, and this ADR records what a stop now
does to a run inside them.

## Risks / Trade-offs

- [A double SIGINT (`force_exit`) or a SIGKILLed daemon skips the interrupt] →
  the crash path is unchanged and already covered: PID-file orphan detection
  plus the unfinished journal record; the next start reports `orphaned` (live
  survivor) or the record stays `finished` false.
- [A start call in flight when the signal claims the slot after the interrupt
  checked it] → the run spawns into a dying daemon and becomes an orphan; the
  PID file covers it exactly as the crash case. Rare window, no new state.
- [A pretend run interrupted at stop is invisible after the restart] → accepted:
  a pretend run changes no host state, carries no journal record, and re-plans
  in seconds; the kill still happens, so nothing survives.
- [The journal or pointer write fails at stop time] → WARNING logged, the kill
  proceeds, and the status report degrades to the pointer-only shape (decision
  4) or stays `idle` (both writes failed) — the host decision (run dead) is
  never held hostage to the audit.
- [Stop time grows by the kill grace] → bounded at ~5–6 s (grace + SIGKILL
  confirmation), far under the 90 s cap; ADR 0029's cap semantics survive.
- [The pointer goes stale after a rollback to a pre-change package] → harmless:
  old code never reads it; a forward upgrade resumes reporting until the next
  run claim clears it.
- [SDK or uvicorn refactor moves the shutdown sequence] → the interrupt hangs
  off `DrainServer.shutdown()`, a stable uvicorn seam already carrying the
  drain hook; the unit tests pin the ordering (interrupt completes before the
  connection wait).

## Migration Plan

No data or configuration migration: the journal keeps its shape (one new
terminal result), the pointer file is created on first interrupt, and the unit
is untouched. Deploy is a normal emerge of the new version; rollback is the
previous package version — a stale pointer is inert for old code (risk above).
Verification: unit tests with the runner's seam pattern (no Gentoo or Portage —
fake runs over the replaced spawn/kill seams), an integration-tier check of the
pointer and the status fallback, and a QEMU check extending `restart-drain.sh`'s
shape: stop the VM service during a fake run, assert the fast stop, the
`interrupted` journal record, and the post-restart status report.

## Open Questions

None — the model (interrupt, not wait), the unit posture (unchanged,
verified), the pointer, and the two discovery surfaces are settled with the
operator.