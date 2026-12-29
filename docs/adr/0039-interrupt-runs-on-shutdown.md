# 0039. The stop interrupts the tracked runs; the pointer carries the story

A `systemctl stop` (or restart) with a background run in flight used to be
orphan-and-hope: the daemon exited, systemd's cgroup kill or the 90 s stop
timeout killed `emerge`, and the run's journal record stayed `finished:
false` — "outcome unknown" was the only signal. After the restart the status
tools reported a bare `idle`, and a client that lost its context had no way
to learn that package work was cut short. This record pins the replacement
model: **interrupt, don't wait** (`interrupt-runs-on-shutdown`).

What this commits to:

- **The stop interrupts the tracked runs.** When the shutdown signal lands
  while the service tracks a run — a package run in the single slot or a
  synchronization — the shutdown interrupt (1) finalizes the run's journal
  record with an `interrupted` result (reason: the service was stopped; the
  run's process group was terminated), (2) writes the pointer entry, and
  (3) kills the run's whole process group with a bounded, waitable
  SIGTERM → 5 s grace → SIGKILL → confirm sequence — awaited to completion,
  off the event loop — before the process exits. The stop grows by the kill
  grace at most (~5–6 s), far under the 90 s cap; the run's duration never
  bounds it. Waiting for a run to finish during a stop was the explored and
  rejected alternative.
- **`interrupted` is its own terminal state.** Not `cancelled` — whose
  reason means an operator's `cancel_install` — and not `orphaned`, whose
  meaning is a live survivor. The three terminal stories answer different
  questions: who stopped the run, what survived, what to do next. The
  journal's first-finalize-wins flag settles the hook-versus-runner race:
  the runner's late outcome report can never rewrite the interruption.
- **The pointer file carries the interruption across the restart.**
  `<data>/interrupted-runs.json` — at most one slot run and one sync entry,
  each naming the kind, the targets, the finalized record's
  `(session, record_id)`, and the interrupted-at time. It sits between the
  journal (the full story) and the status tools (the polled surface): an
  idle-path journal scan would be O(journal) per poll and grow forever,
  while the pointer is O(1) with one owner per lifecycle event — written at
  the interrupt, cleared when a new run claims the slot or a sync starts,
  so the report lives exactly until it is superseded. An unwritable journal
  or pointer degrades the report to the pointer-only fields; the host-state
  decision (the run is dead) is never held hostage to the audit.
- **The hook hangs off `DrainServer.shutdown()`, injected as a callback.**
  The interrupt runs at the top of the shutdown sequence: the journal
  finalization lands early — a later SIGKILL (the cap, a double-SIGINT force
  quit) must not eat it — while the kill's waits never block the loop,
  because uvicorn's connection wait (in-flight tool calls) runs after and
  needs it. `shutdown_drain.py` keeps importing no run module. Reaching into
  the SDK's lifespan was rejected — private API, as ADR 0029 already
  reasoned.
- **The unit stays on the default `KillMode=control-group` — verified.**
  systemd 261 semantics verified on the host with transient units: a stop
  SIGTERMs the whole cgroup (the detached `emerge` tree included —
  `start_new_session` leaves the cgroup) and waits for it to empty until
  `TimeoutStopSec`, then SIGKILLs; a lingering child delays the stop. The
  hook's bounded SIGKILL is what makes the cgroup empty at once, so the two
  converge and no unit change is needed. `KillMode=process` — return as soon
  as the main process exits and leave children running — would be
  unnecessary and would orphan the very trees this record cleans up.
- **ADR 0029 survives untouched.** The drain's semantics — end idle streams,
  reject new `/mcp` work, wait for in-flight tool calls — and the 90 s cap
  are exactly what this builds on: the interrupt is one more step at the top
  of the same shutdown sequence, and the crash path (a daemon that dies
  without running the hook) keeps PID-file orphan detection plus the
  unfinished journal record.
- **The interruption is discoverable both ways.** A client that remembers
  its work polls the status tools: their idle path reports `interrupted`
  from the finalized record until a new run supersedes it. A client that
  does not gets the `start_session` refusal's recall digest — the adopted
  session's recent recorded calls, the total count, and the interrupted
  run's story inline when the newest finished record carries one — because
  an active session at `start_session` time is the only observable sign the
  client lost its context. No new tools, no proactive push.

Rejected alternatives:

- **Waiting for the run during the stop** — the run's duration, not the kill
  grace, would bound the stop; a long merge would stall the restart to the
  cap and hand the cleanup back to systemd.
- **Scanning the journal on the status tools' idle path** — unbounded read
  cost on a polled path, and no place to hang the "superseded" clearing.
- **`cancel_active()`'s fire-and-forget kill at shutdown** — a daemon thread
  outliving the process is exactly the failure mode; the interpreter kills
  daemon threads at exit, leaving the group half-signalled.
- **A logging notification pushed when a client connects** — proactive, but
  it needs notification plumbing per connection, clients surface
  notifications inconsistently, and it would fire for clients that remember
  just fine.
