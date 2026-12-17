# Design

## Context

The status tools are the pull-style window into background runs: while a run
is in flight a poll carries only the current moment (`state`,
`current_package`, `phase`, `elapsed`), and the terminal states carry the
finished lists. The host also carries the full event history: Portage stamps
`/var/log/emerge.log` on the host clock, and `package_install_history` /
`package_uninstall_history` read it with `since`/`until`/`last` windows
(archived `add-history-time-filter`), working during a run. Rendering of
every reported timestamp is committed by ADR 0031 to one shared helper
(`timestamps.py`): host-local ISO-8601 with an explicit UTC offset, second
precision, storage epoch; window input honors an explicit offset and reads a
naive value as host-local. One tool predates the convention's completion:
`search_status` still passes `time.time()` floats through its job snapshot.

## Goals / Non-Goals

**Goals:**

- Every status response names the server's clock at the call moment
  (`observed_at`), so a client can anchor time-window queries on the host's
  clock instead of its own.
- The three package status tools point the polling client at the history
  tools, so the interval between polls becomes reportable ("five minutes
  passed, packages A, B, and C were installed").
- `search_status` reports its timestamps through the ADR 0031 helper like
  every other tool.

**Non-Goals:**

- No raw output lines in status payloads — the failed-status "no output
  tails" principle stands; diagnosis stays with the diagnostics maps and the
  filesystem tools.
- No cursor or window parameters on the status tools; the history tools keep
  their own windows.
- No changes to the history tools' behavior or contract.
- No per-package guidance: the hint speaks of the interval's history as a
  whole (maintainer's correction), never of one package.
- No new ADR: ADR 0031 already commits the rendering convention, and an
  anchor field on status responses is a response convention, not an
  environment or architecture decision — the `query-conventions` spec
  carries it.

## Decisions

### 1. The anchor is the server's clock, rendered through the shared helper

The log lines the client wants to window over are stamped by Portage on the
host clock; a window computed on the client's clock is subject to clock skew
and misses or repeats events. `observed_at` therefore comes from the daemon's
clock at the moment the response is produced, rendered by `timestamps.py` per
ADR 0031 — the same helper the payload's other timestamps use. Pass-through
is lossless in both renderings the parser accepts: an explicit offset is
honored as the instant it states, and a naive value is read as host-local
(ADR 0031; `package_history`'s lenient-input parsing).

Alternatives: UTC rendering — rejected, ADR 0031 settled on host-local with
offset; a naive local string without offset — rejected, it lands in the DST
fold resolution path for no gain and breaks the "explicit offset" commitment;
a server-side cursor or token scheme — rejected, one timestamp field solves
the stated need and the client already keeps its responses in context.

### 2. One shared requirement in `query-conventions`, not five per-capability ones

The five status tools span five capabilities. The project already settles
cross-cutting response behavior in `query-conventions` once — "This refusal
is one shared convention defined here, not restated per tool" (the sync
refusals) — and restating the same field in five specs invites drift. The
delta adds a single requirement there.

### 3. `history_hint` is guidance text, not a requirement

The failed status already carries `next_step` — guidance that no spec names
(verified: zero `next_step` matches across `openspec/specs`). The running
`history_hint` follows that precedent: a short string in the payload pointing
at `package_install_history` / `package_uninstall_history`, plus the full
recipe in the tool descriptions (the SDK takes `__doc__`) and docs. The
recipe carries what the payload cannot afford to repeat: window on the
previous observation's `observed_at`, bootstrap from `started_at` for the
first call, the caveat that the in-progress package may read `failed: true`
until its completion line lands (the `package-history` "call during an active
build" scenario), and the host-wide scope of the log.

### 4. The hint rides real runs' `running` only

The maintainer scoped it to "in addition to what the status reports about
'now'". `orphaned` is not "now"; `failed` already points at diagnostics via
`next_step`; `completed` already carries the merged/unmerged lists. The hint
anywhere else is noise.

Within `running`, the hint rides the real-run branch only: a pretend install
and a pretend depclean resolve and plan but merge and unmerge nothing — the
depclean planner's running payload carries no `current_package` at all — so a
hint pointing at the merge/unmerge history would promise what the run cannot
deliver. Uninstall runs have no pretend mode (ADR 0025's two-phase removal),
so `uninstall_status` carries the hint on every `running` response.

### 5. The interval source is the history tools, not the runner's in-memory list

The runner already accumulates the run's completed packages in memory
(`InstallRun.merged`, fed from the `>>> Completed` markers), and the running
status hides it. Exposing it was considered and set aside: the list carries
no timestamps (the interval narrative wants them), it dies with the daemon
(the orphaned case loses it, while emerge.log survives a restart), and a
large update would grow the payload without bound. The history tools already
exist, paginate, and window — reuse over new plumbing. If the payload-growth
or orphan cases ever bite, exposing a bounded merged-so-far in the running
status stays open as a complement, not a replacement.

### 6. Normalizing `search_status` completes ADR 0031

ADR 0031 commits every reported timestamp to the shared helper; the job
snapshot's `started_at`/`finished_at` are raw `time.time()` floats — the one
reporting path the `local-time-convention` change missed. No spec names
`search_status`'s timestamp format (verified: zero `search_status` matches
across `openspec/specs`), so the normalization is implementation completion
with no delta. The snapshot renders through `timestamps.format_local`; the
`None` case (job not started/finished) passes through as `None`, which the
helper's overloads support. Leaving it was rejected by the maintainer: two
timestamp representations in one API is the drift ADR 0031 exists to prevent.

## Risks / Trade-offs

- **Same-second overlap.** Bounds are inclusive and rendering is second
  precision, so an event exactly at an anchor can appear in two consecutive
  windows. Harmless for the narrative use (polls sit minutes apart); not
  worth a strictness mechanism.
- **The log is host-wide.** An operator's direct emerge falls inside an
  interval window too. The guidance states the scope honestly; the daemon's
  single-slot model keeps the case rare.
- **The `failed: true` misread.** A client that windows without the caveat
  reports the in-progress package as failed. The caveat lives in the
  descriptions and docs, not the payload — payload brevity won; the prompt
  review task is the check that the guidance reads correctly in a transcript.
- **`search_status` contract change.** `started_at`/`finished_at` change type
  (float → string). The project is pre-release with the maintainer owning
  clients; the prompt review covers the test prompts.