# Tasks

## 1. The interrupt mechanism (shutdown side)

- [x] 1.1 Add the `INTERRUPTED` terminal state and own the interrupted-run payload:
  `RunOutcome.INTERRUPTED` in `install_state`, the sync phase likewise in
  `sync_state`, and one payload builder for the `interrupted` result (kind,
  targets, started/interrupted times, the reason — "the service was stopped;
  the run's process group was terminated" — and the recovery line: restart the
  run, already-merged packages are skipped; for sync: restart the
  synchronization). Verification: unit tests — the payload shape is stable and
  carries the recovery line; a tracked run accepts the interrupted transition
  and a later outcome report cannot rewrite it.
- [x] 1.2 Add the pointer store for the interruption: a small JSON file under
  the configured data directory (`<data>/interrupted-runs.json`, at most one
  slot run and one sync entry) carrying kind, targets, the finalized record's
  `(session, record_id)`, and the interrupted-at time; a read helper for the
  status tools; cleared when a new run claims the slot (`try_begin`) or a sync
  starts. Verification: unit tests — write/read/clear lifecycle; a cleared
  pointer reports nothing; the file is created under the data dir and never
  under the journal's `history` tree.
- [x] 1.3 Add the bounded, waitable kill: SIGTERM the group, wait the 5 s
  grace, SIGKILL what is left, confirm death — awaited to completion, with
  the waits off the event loop (thread offload, the `cancel_active` pattern).
  `cancel_active()` stays fire-and-forget for the operator tool. Verification:
  unit tests over the seam-replaced spawn (a real `sleep` process): the kill
  returns with the group dead, bounded by grace plus confirmation; a run with
  no recorded pid is a no-op.
- [x] 1.4 Add the orchestration (`shutdown_interrupt` module): on interrupt —
  read the slot and the sync state; finalize each tracked run's journal record
  with the interrupted payload (best effort: a write failure logs a warning
  and never holds the kill); write the pointer entries; run the bounded kill
  for each live pid; one INFO record naming what was interrupted and killed
  (ADR 0018 taxonomy). Verification: unit tests — record finalized, pointer
  written, group killed, all before the function returns; an unwritable
  journal still kills and returns; no run tracked is a no-op.
- [x] 1.5 Wire the interrupt into the shutdown sequence: `DrainServer` gains an
  optional async `interrupt` callback; its `shutdown()` override requests the
  drain (idempotent), awaits the interrupt, then delegates to uvicorn's
  `shutdown()`; `serve()` wires the callback. `shutdown_drain.py` keeps
  importing no run module. Verification: unit tests — the interrupt completes
  before the delegation to uvicorn's shutdown (ordering pinned with a fake
  interrupt); the drain module's import surface is unchanged.

## 2. The status tools report the interruption

- [x] 2.1 `install_status`: the idle path (no in-memory run, no live orphan
  pid) consults the pointer and reports `interrupted` from the finalized
  record — kind, targets, time, recovery line; pointer-only fields when the
  record cannot be read; nothing when no pointer names an install-family run.
  Docstring carries the new state and the after-restart behavior. Verification:
  unit tests — interrupted report shape; superseded once a new run starts;
  degraded report with an unreadable record; plain `idle` with no pointer.
- [x] 2.2 `uninstall_status` and `depclean_status`: the same idle-path
  consultation for their kinds; docstrings updated. Verification: unit tests
  per tool — interrupted report, supersession, `idle` fallback.
- [x] 2.3 `sync_status`: the same consultation for the sync kind — `interrupted`
  is new vocabulary for this tool (it had `idle/running/completed/failed`);
  docstring updated. Verification: unit tests — interrupted report with the
  targeted repositories; supersession by a new sync; `idle` fallback.

## 3. The start_session refusal recalls the session

- [x] 3.1 `handle_start_session`: on `session_already_active`, add the `recall`
  digest — the session's recent recorded calls (tool, local time, `finished`
  flag, newest-first within a fixed bound of 8), the total record count, the
  interrupted run's identity and recovery line when the newest finished record
  carries one, the `get_session_record`/`get_session_meta` pointer, and the
  choice (continue under the session, or `close_session` and start fresh). The
  success path is unchanged. Docstring updated. Verification: unit tests —
  digest shape and bound; interrupted highlight inline; success path carries no
  digest; a session with no records recalls emptily without failing.

## 4. ADR, docs, and prompts

- [x] 4.1 Write ADR 0039 (`docs/adr/`): the interrupt-rather-than-wait stop
  model; the verified systemd 261 kill semantics that keep the unit on the
  default `control-group` (stop SIGTERMs the cgroup and waits for it to empty;
  `KillMode=process` would be unnecessary); the pointer's place between the
  journal and the status tools; ADR 0029's drain semantics and 90 s cap survive
  untouched. Verification: `make doc` builds with `--strict`; the ADR is short,
  numbered, in English.
- [x] 4.2 Update the operator docs that carry the changed contracts:
  `docs/package-installation.md`, `docs/package-depclean.md`,
  `docs/package-removal.md`, `docs/repositories.md` (the status vocabularies),
  `docs/session-history.md` (the refusal's recall digest), and
  `docs/deployment.md`'s run-model passage (a controlled stop now interrupts
  and records; a crash still orphans). Verification: `make doc` builds;
  `grep -rn "idle | running | completed | failed | cancelled | orphaned" docs/`
  shows the updated vocabularies including `interrupted`.
- [x] 4.3 Review and update `tests/prompts/` (the Covers blocks and the prompt
  text) for the five changed tools — `start_session`, `install_status`,
  `uninstall_status`, `depclean_status`, `sync_status`: names stay valid while
  the prompts go stale. Verification:
  `tests/unit/test_prompt_coverage.py` passes.
- [x] 4.4 Check the README tools section between the `tools:start`/`tools:end`
  markers for drift: no tool was added, renamed, or removed, but the first-
  sentence summaries of the five changed tools come from their docstrings.
  Verification: manual review that the section equals
  `build_server(...).list_tools()` summaries; regenerate if drifted.

## 5. Integration verification (VM only)

- [x] 5.1 Add the integration test (never on the host — ADR 0014): start a real
  run through the suite's existing run fixture, SIGTERM the server subprocess
  mid-run, and assert the service exits promptly (well under the stop timeout),
  the run's process group is dead, and the journal record reads `finished`
  true with `interrupted`; restart the server and assert the status tool
  reports `interrupted` until a new run supersedes it. Verification:
  `make qemu_test` is green in the VM.

## 6. Final gate

- [x] 6.1 Full local gate green: `make check` (ruff, mypy strict, unit tests)
  passes after all groups land.