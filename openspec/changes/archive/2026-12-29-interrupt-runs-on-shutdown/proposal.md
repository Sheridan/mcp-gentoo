# Proposal

## Why

When the service stops while a background run (install, uninstall, depclean,
repository sync) is in flight, today's behavior is orphan-and-hope: the daemon
exits, systemd's cgroup kill or the 90 s stop timeout kills `emerge`, and the
run's journal record stays `finished: false` — "outcome unknown" is the only
signal. After the restart, `install_status` and friends report a bare `idle`
("no run has been started since the daemon started") even for a run interrupted
mid-merge, and a client that lost its context has no way to learn that package
work was cut short. The operator's restart looks like the work never existed.

Exploration settled the replacement model: on stop, interrupt the run cleanly —
journal the interruption, kill the process tree, exit fast — and make the
interruption discoverable afterwards, both by a client that remembers its work
(status polling) and by one that does not (an unclosed session the client does
not remember is the trigger to recall what that session was doing and where it
stopped).

## What Changes

- **Shutdown interrupts the active run instead of orphaning it.** The shutdown
  drain (ADR 0029) gains a hook: when the signal lands while a run is tracked,
  the service finalizes the run's journal record with an `interrupted` result
  ("had to interrupt the process — the service is stopping"), kills the run's
  whole process group with a bounded SIGTERM → grace → SIGKILL sequence that
  completes before the process exits, then exits. Stop stays fast: the kill is
  bounded (~5 s), far under the 90 s cap.
- **`interrupted` becomes a distinct terminal state** of the run status tools —
  not reusing `cancelled`, whose reason means an operator's `cancel_install`.
- **The run status tools report an interruption across the restart.**
  `install_status`, `uninstall_status`, `depclean_status`, and `sync_status`
  — with no in-memory run and no live orphan pid — consult the journal for the
  most recent interrupted run and report `interrupted` with its story (kind,
  targets, when it was interrupted, and the recovery line: restart the run —
  already-merged packages are skipped) instead of a bare `idle`.
- **The `start_session` refusal becomes a session recall.** An active session
  at `start_session` time means the client lost its context (restart, new
  conversation). The `session_already_active` refusal carries a bounded digest
  of that session — what was done (the recorded calls: tool, time, finished
  flag) and where it stopped (the last record; an interrupted run's story
  highlighted) — plus a pointer to `get_session_record` for the full picture.
- **No systemd unit change and no new tools.** Verified on systemd 261: the
  default `KillMode=control-group` converges with the hook's kill (systemd
  SIGTERMs the cgroup; the hook's SIGKILL guarantees the cleanup), and stop
  returns in seconds. The recall rides the existing `start_session` refusal;
  the status fallback rides the existing status tools — both vocabulary
  additions are additive, no tool is added, renamed, or removed.

## Capabilities

### New Capabilities

None — every behavior change lands in an existing capability.

### Modified Capabilities

- `server-lifecycle`: new requirement — the shutdown drain interrupts a tracked
  active run (finalize the journal record, bounded kill of the process group)
  before the process exits; the existing drain, rejection, wait-for-in-flight,
  and 90 s-cap requirements are unchanged.
- `session-history`: the `start_session` refusal carries the active session's
  recall digest; a graceful shutdown finalizes an interrupted run's journal
  record, so "a daemon death leaves `finished` false" now describes crashes,
  not controlled stops.
- `package-installation`: `install_status` gains the `interrupted` state,
  reported from the journal when the run was interrupted by a shutdown; the
  journal record is finalized by the runner or, on a controlled stop, by the
  shutdown hook.
- `package-removal`: `uninstall_status` gains the `interrupted` state.
- `package-depclean`: `depclean_status` gains the `interrupted` state.
- `repositories`: `sync_status` gains the `interrupted` state; an interrupted
  sync's journal record is finalized by the shutdown hook.

## Impact

- **Code**: `shutdown_drain.py` (the interrupt hook), `install_runner.py` /
  `install_state.py` (bounded kill-before-exit, interrupted finalization),
  `sync_state.py` / `repo_sync.py` (the same for sync), `session_history.py`
  (the recall digest), the four status handlers (the journal fallback),
  `session_journal.py` (digest reads over the existing call records).
- **Tool contracts**: the `status` vocabulary of the four run-status tools
  grows by `interrupted` (additive); the `start_session` refusal gains digest
  fields (additive). Docstrings — the clients' tool descriptions — change with
  them, so the prompt-coverage review applies.
- **Journal**: run records gain an `interrupted` terminal result; existing
  records and the `finished` semantics are unchanged.
- **Deployment and packaging**: the systemd unit is unchanged (verified
  semantics above); no new dependencies; the modules ship with the package.
- **Conventions**: logging — the drain's new interrupt/kill records follow the
  ADR 0018 level taxonomy (operational trace at INFO, an unwritable journal at
  warning). Portage access, secrets, and the bind posture are untouched.
- **Environment constraints verified during exploration** (not assumed):
  systemd 261 on the host — `KillMode=control-group` delays a stop by lingering
  cgroup children until `TimeoutStopSec` then SIGKILLs them; `KillMode=process`
  returns as soon as the main process exits and leaves children running. MCP
  SDK 2.4.0 — `finalize_record` is first-finalize-wins and accepts closed
  sessions, so the hook-versus-runner finalization race settles safely. The
  drain of ADR 0029 already provides "wait for in-flight tool calls, exit at
  once when idle" — this change builds on it. (Noted, out of scope: the QEMU
  `restart-drain.sh` check is manual and was not re-run after the MCP SDK
  2.3 → 2.4 upgrade.)