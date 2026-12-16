# Design

## Context

See proposal.md — Why, and the environment constraints verified against the
target host. What shapes the approach:

- The emerge log is the only event timeline on the host; its markers were
  verified against the Portage 3.x source and a live 13.7 MB log spanning
  March 2022 → December 2026.
- The project already owns the conventions this change rides on: atom
  grammar and pagination (query-conventions), the `portage.config` facade
  (ADR 0003, foundation design decision 13 — API for reads, subprocess only
  where no API exists), the read-only registration pattern
  (`_TOOL_HANDLERS` table + `READ_ONLY` annotations, docstring =
  client-facing description), and the page-validation pattern of
  `package_files._require_page`.
- The reference host proves the hard cases are real, not theoretical:
  concurrent emerge runs interleaving in the log (2022), packages retried
  dozens of times after failures, and two start-marker formats across the
  Portage 2.x → 3.x generation change.

## Goals / Non-Goals

**Goals:**

- Two read-only tools (`package_install_history`,
  `package_uninstall_history`) answering "when was this package installed /
  updated / removed, and did any attempt fail?" from the emerge log.
- Failure marking that hides nothing: inferred for installs (the log has no
  explicit build-failure marker), exact for uninstalls (explicit failure
  marker).
- The full query-conventions contract: atom parameter, offset/limit/total
  pagination, deterministic ordering, source identified in the response.

**Non-Goals:**

- Rotated or compressed logs (`emerge.log.1`, `.gz`) — current file only.
- Build duration per event (needs start/completion pairing across marker
  generations for little gain in v1).
- Removal reason (replacement vs explicit `--unmerge` vs depclean) — not
  recoverable from the success line.
- genlop parity beyond history: current-build view (`-c`), sync history
  (`-r`), timing (`-t`).
- A cache or a background-job pattern; a failures-only tool.

## Decisions

### 1. The log is parsed natively — no `genlop`/`qlop` subprocess, no new dependency

The data is a plain text file the process can read directly, so decision 13's
split puts this on the read side: in-process parsing. The subprocess
precedents (`smartctl`, `lspci`) do not apply — there the tool *is* the only
API to kernel/hardware data; here the file is the data and genlop/qlop are
merely its reference parsers (both verified to read exactly the markers this
design uses). Shelling out would add an optional-runtime dependency, force
re-parsing human-oriented ANSI output, and still leave pagination and atom
filtering to build ourselves. A full parse measures 94 ms on the reference
log — fast enough that a job pattern (the `install_packages` shape) would be
overhead, not help.

Alternatives considered: vdb `BUILD_TIME` alone (current state only — not a
history); the binhost `PKGDIR` (opt-in, partial, an artifact store not a
timeline); `genlop`/`qlop` subprocess (above).

### 2. One entry per event; `failed` is an optional boolean, present only when true

Entries carry `time` (ISO-8601 UTC from the line's epoch prefix) and `cpv`.
A `failed: true` field marks the unsuccessful events; successful entries
carry no field (the operator's decision: optional field, default false —
serialization keeps the common case compact, 15 193 of 15 566 install events
on the reference host are successes).

- Install tool: a completed merge is an entry at its `::: completed emerge`
  epoch; a merge start with no recorded completion is an entry at its start
  epoch with `failed: true`. The log cannot distinguish a failed build from
  an interrupted run (verified: the failure message goes to the status
  display only, `_emerge/Scheduler.py`); the operator accepted this
  ambiguity — the tool reports the fact ("no completion recorded"), never a
  guessed cause.
- Uninstall tool: `>>> unmerge success:` entries; `!!! unmerge FAILURE:`
  entries with `failed: true` (explicit marker, `vartree.py` — exact, no
  inference). An unmerge start carrying neither marker (an interrupted
  unmerge — exactly one on the reference host) is not reported: inference
  was accepted for installs only.

Alternatives considered: a `result` enum (`completed|incomplete`) —
superseded by the operator's boolean decision; a separate failures tool —
rejected to keep one concept per tool and because hiding failures from the
timeline contradicts "Tool output hides nothing".

### 3. Failure inference pairs by a per-CPV stack, not by run boundaries

Each merge start pushes `(epoch, i, N)` onto a stack keyed by CPV; each
completion pops the most recent start of the same CPV; whatever remains
stacked at end-of-log is `failed: true`.

Why the stack: the reference host's 2022 log contains genuinely concurrent
emerge runs whose lines interleave, so run boundaries (delimited by
`Started emerge on:`) misattribute events — naive run-boundary pairing
produced 24 false incompletes inside `exiting successfully` runs. The stack
is immune to interleaving (it never assumes adjacency) and to retries across
time: a killed start followed later by a successful start of the same CPV
leaves the killed one incomplete while the completion pops the later start.
Pairing on the exact `(i, N, cpv)` triple across arbitrary windows was
rejected — the same package at the same counter recurs across runs (the
reference host retried one-package runs dozens of times), which would
falsely complete killed starts.

Orphan completions (a completion whose start is gone — possible only with a
rotated log head; zero on the reference host) are tolerated: they pair
nothing and are counted, never fatal.

### 4. The atom parameter follows query-conventions unchanged; matching uses Portage's atom machinery against entry CPVs

No `*` wildcard: Portage's own `Atom` rejects it (verified) and the
convention forbids silently widening — the operator dropped it. Omitted
parameter yields the full history ("Omitted filter parameters yield the full
result set"). Matching parses the atom once with `portage.dep.Atom` and
tests each entry CPV with Portage's own matching — not `portdb.xmatch`,
because history CPVs may no longer exist in any tree. Slot and USE suffixes
are accepted by the grammar but ignored when matching (log CPVs carry no
slot); the docs page states this — verified against the host's Portage:
`Atom.match` ignores the suffixes by itself, so the rule needs no
special-casing. Invalid atoms report `invalid_atom` per the shared
convention.

### 5. The log path comes from the Portage `EMERGE_LOG_DIR` setting, never hardcoded

Resolved through the existing `portage.config` facade (the same seam the
keyword/license tools use), defaulting to `/var/log/emerge.log` as Portage
does. genlop resolves the same setting (via `portageq`); we do it in-process.
Only the current file is read; the response always names its `source`, so a
rotated history is visibly out of scope rather than silently truncated.

### 6. Missing or unreadable log is a distinct status, not an empty success

When the log is absent or unreadable the tool reports `log_unavailable` with
a reason naming the path and the error. Returning `ok` with empty entries
would be indistinguishable from "no history" — the response must not hide
that the source itself could not be read ("Tool output hides nothing").

### 7. Stateless fast reads; each call is a fresh point-in-time scan

Handlers are plain synchronous functions: the SDK runs sync handlers on a
worker thread (`FuncMetadata.call_fn` → `anyio.to_thread.run_sync` — the
mechanism the build-diagnostics and package-info tools already ride on),
so the 94 ms scan never touches the event loop. No cache, no job id, no
progress notifications (the tool is not long-running: 94 ms per 13.7 MB,
~1 s per 140 MB). Consequently a call during an active emerge run may
read an in-progress merge as `failed: true` until its completion line
lands — a documented race, resolved by calling again; detecting
in-progress merges would mean process inspection the v1 does not need.

### 8. Parser accepts both start-marker generations; the completion and unmerge markers are the stable spine

`>>> emerge (i of N) <cpv> to /` (Portage 3.x, `_emerge/MergeListItem.py`)
and `>>> Emerging (i of N) <cpv>` (2.x) both parse; `::: completed emerge`
is format-stable across the generations (genlop 0.30 already dropped the old
start form). Unmerge markers: `>>> unmerge success: <cpv>` and
`!!! unmerge FAILURE: <cpv>` (`vartree.py`). The epoch prefix is matched
leniently (`\d+:`, not genlop's fixed 10 digits). Lines matching no known
marker are skipped — the markers are the contract, the log's other prose is
not.

### 9. Placement: one module, both tools, README block in the History domain

`src/mcp_gentoo/package_history.py` owns the parser and both handlers,
registered through the `_TOOL_HANDLERS` + `READ_ONLY` pattern — the
`session_history` precedent (one module, many tools) fits: one source, one
parser, one contract shape. The README block joins the existing History
domain; docs page `docs/package-history.md`. No new ADR: the architectural
question (subprocess vs in-process read) is already decided by ADR 0003 and
foundation design decision 13 — this change applies them, and the rest is
tool-level design recorded here.

## Risks / Trade-offs

- [An in-progress build reads as `failed: true` until it completes] →
  Documented race (decision 7); the tool is a snapshot reader, re-calling
  resolves it. Not worth process inspection in v1.
- [Inferred failures conflate build failure with interrupted run] →
  Accepted by the operator; the response states the fact, the docs page and
  handler description carry the ambiguity note; no guessed cause anywhere.
- [A binpkg install might skip the completion line] → Resolved in the
  source: both merge paths build the same `EbuildMerge` task (ebuild path:
  `EbuildBuild.py`; binpkg path: `Binpkg.create_install_task`), and its
  `_merge_exit` writes the `::: completed emerge` line unconditionally on
  success — binpkg installs pair like any other merge, and the reference
  host's data agrees (0 orphan completions). These are Portage internals;
  marker drift would hit genlop/qlop equally — they parse the same lines —
  and the parser skips unknown lines rather than failing.
- [Old logs may carry the 2.x start format] → Both forms parse (decision 8).
- [Rotated logs hide older history] → Out of scope by decision; `source`
  names exactly what was read.
- [Total mixes successes and failures] → Intended: the timeline is the
  contract; the `failed` field separates the kinds per entry.
- [Huge logs slow the call] → 94 ms/13.7 MB measured; worker-thread scan
  keeps the event loop clean; no cache to invalidate.

## Migration Plan

None — two new read-only tools, no data migration, no configuration change.
Rollback is reverting the change.