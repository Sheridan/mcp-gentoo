# Design

## Context

See proposal.md — Why. The state that shapes the approach:

- ~24 mutation tools across eight registry modules change the host as root;
  every other tool reads. No durable record of mutations exists — the stderr
  log (ADR-0002/0018) is an operational trace, not a journal.
- `sync_state.py` sets the precedent for daemon state that outlives calls:
  an in-memory tracker behind a lock plus an on-disk PID file for restart
  survival.
- The protection model (filesystem-protection) already carries a dynamic,
  runtime-derived protection rule — the own-config-file rule — and a
  built-in minimum that configuration cannot remove.
- query-conventions owns cross-cutting tool behavior ("one shared convention
  defined here, not restated per tool" — the `sync_in_progress` precedent),
  pagination for unbounded lists (default limit 512), and "tool output hides
  nothing" (no silent caps).
- Environment constraint, verified on the target host: Python's `os.stat`
  exposes no create/birth time — `st_birthtime` is absent and `st_ctime` is
  inode-change time. Nothing in this design may key on file create time.

## Goals / Non-Goals

**Goals:**

- A durable, host-lifetime audit trail: every successful mutation recorded
  with parameters and result, grouped into sessions, annotated with reasons.
- One shared gate-and-record code path for all mutation tools — no per-tool
  copies.
- A journal a human can read with the service broken: local-time directory
  names, plain files, no service needed to interpret them.
- Restart continuity and test isolation.

**Non-Goals:**

- Protection against a root attacker on the host (the protection is against
  the file tools, not the OS).
- Rotation, retention, or cleanup — the journal spans the host's life by
  design.
- Encryption of journal content.
- Cross-host aggregation; replacing or feeding the stderr log.
- Gating read tools, `mark_news_read`/`mark_news_unread`, or
  `extract_package_source` — decided not host mutations.

## Decisions

### 1. The audit unit is a session; one session is active at a time

A session spans one user request — however many tasks and changes it
involves — opened explicitly by `start_session` and closed when the request
is fulfilled, by `close_session` or by lapse (decision 4). All host
mutations happen only inside the active session; every other mutation
refuses with `no_active_session`.

Why a session and not the earlier per-call or per-second shapes: the server
cannot know LLM turn boundaries, and a wall-clock grouping (per-second
directories) both splits bursts that cross a boundary and glues unrelated
calls that share one. A session gives the comment ("why did we do this?") a
natural referent — one reason usually covers a whole request, not one call.
One active session removes all addressing ambiguity: a mutation tool never
has to choose which journal to write.

Alternatives considered: per-call record files (precise, but comments cannot
group a request's work); per-second batch directories (arbitrary boundaries,
shared-file races); multiple concurrent sessions (mutations could not pick a
journal; `list_sessions`/`get_session_record` addressing becomes ambiguous).

### 2. Session directory: local `YYYY.MM.DD_HH.MM.SS.mmm`, zero-padded milliseconds

The name is the session's identity and human-readable timeline: local time so
an administrator reads it without clock math when the service is broken.
Milliseconds, zero-padded, keep lexicographic order equal to chronological
order — which decision 4's liveness rule depends on — and kill the
close-then-start-within-one-second collision without an ugly suffix
(close→start round-trips are always longer than a millisecond, so two
sessions cannot share an instant).

Alternatives considered: second precision plus a collision suffix (chosen
against in discussion — ms is cleaner and keeps names sortable); UTC names
(unreadable for the local admin; the human-readability point was the whole
reason for directory timestamps).

### 3. Record and comment ids: epoch microseconds, assigned under the journal lock

Each call record and each comment carries an epoch-microsecond id — absolute,
DST-proof, and unique across parallel same-second mutations. Ids are assigned
under the journal lock with a monotonic guard (an id never repeats, even if
the clock steps backwards). `tools_called.json` is a JSON object keyed by
record id, each entry `{tool, parameters, result, finished}`; comments are
one markdown file per `add_session_comment` call, `<id>.md`, a local-time
header line and the text below. One file per comment means parallel writers
cannot interleave text inside a file — the reason comment append moved off
the original single-file-with-headers shape.

Journal writes are serialized by an in-process lock (the `sync_state`
pattern); the daemon is the only writer, so no cross-process lock exists.

Alternatives considered: per-call files (more inodes, no benefit — the object
gives O(1) finalize-by-id lookup); a JSON array (loses the id-keyed
lookup); appending comments into one file (write races, merge conflicts).

### 4. Liveness: most recent directory by name, newest file mtime within 24 h, not closed

A session is active only when its directory is the most recent by name, it
carries no `closed_at` in `session.json`, and its newest file's `mtime` is
within 24 hours. The server adopts the most recent qualifying session at
startup — restart continuity without extra state, mirroring the sync PID-file
precedent. Create time is unusable on this host (Context), and directory
names are already sortable timestamps, so nothing needs birth time.

A late comment into an older closed session updates that session's mtimes but
never makes it active: identity is the directory name, activity is
append-only.

Alternatives considered: an in-memory-only active-session flag (lost on
restart — silently breaks audit continuity); a state file naming the active
session (redundant with name-sortable directories; one more thing to get out
of sync).

### 5. The gate and the recording duty are one shared path, called from the handlers

A shared helper is the single implementation of the gate and the recording
duty, and every gated handler calls it: a session check at entry — no active
session → refuse `no_active_session` before anything mutates; the success
exit → one journal entry with the full parameters and the result as returned,
never capped. The convention lives in query-conventions once — the
`sync_in_progress` precedent — and no tool spec restates it. The gated set
is the ~24 mutation tools named in the proposal; news read-state and scratch
extraction are excluded by decision.

The call site is inside the handlers, not a registration-time wrapper, for
two reasons the test structure exposed: the unit suites call handlers
directly (`file_tools.handle_create_path(...)`), so a wrapper would leave
every existing unit mutation test bypassing the gate; and success is handler
knowledge — `file_tools` funnels all seven mutations through the `_finish`
exit, the natural recording hook, while a wrapper would need a per-tool
success predicate to decide what to record and to flag an audit gap. Handler
entry also puts the gate on every call path at once: direct calls, registered
tools, and production.

`sync_repository` records as a deferred-completion mutation: its call is
recorded with `finished: false` and the immediate result, and hands the
record id to the sync tracker.

Alternatives considered: per-tool bespoke gate/record logic (24 copies of
load-bearing code — rejected; the shared helper is the one implementation
the call sites point at); a registration-time wrapper (bypassed by the
direct handler calls the unit suites make, and blind to per-tool success);
MCP-level middleware (cannot know per-tool mutation semantics, arguments, or
success without the same per-tool table, but further away).

### 6. Record only on success; a failed journal write never blocks or hides

Refused and failed calls changed nothing, so they get no entry — the journal
answers "what changed", not "what was tried". When a successful mutation's
journal write fails (disk, permissions), the mutation stands, the result
reports the missing audit record, and the server logs a warning (stderr,
ADR-0002). Refusing the mutation instead would let an audit failure take the
host's management offline; recording the attempt would pollute the unit of
meaning.

### 7. `finished` means concluded, not succeeded; finalization is in place and once

A deferred record starts `finished: false`. When `sync_status` first observes
the synchronization finished — success or failure — it updates that record in
place: `finished: true` plus the final per-repository result. Exactly once:
the flag itself is the dedup guard. Failure concludes too; success-versus-
failure lives in `result`. A daemon death before any observation leaves
`finished: false` — the visible crash signal. Finalization targets the
initiating session's journal even when that session has closed, and never
reactivates it.

Alternatives considered: a separate completion entry (breaks one-record-per-
call and was chosen against in discussion); LLM-comment-only completion (the
LLM may be gone; the user chose automatic finalization); a "succeeded" flag
(conflates clean failure with crash — the two must stay distinguishable).

### 8. Comments are session-level, ungated, and duty-bearing

Comments annotate the session, not individual calls — one reason usually
covers a whole request, and pinning comments to calls was ruled out as
impossible to get right. `add_session_comment` is not gated by liveness: the
reason may arrive after `close_session`. The duty text returned by
`start_session` (canonical wording, English — the whole project's tool
contract language):

```
Session <id> opened. Every host change you make in this session is recorded
automatically to history/<id>/tools_called.json. The session spans the
user's whole request — every task and change it involves. Stay in it, and
call close_session only when that request is fully fulfilled; closing after
individual changes fragments the journal.

Use add_session_comment to explain any change whose purpose is not obvious
from the change itself — for example, when you act beyond the user's literal
request, or make a change that could easily be mistaken for a mistake. One
comment can cover several changes. You decide what counts as important; an
extra note is better than a missing one.
```

Revised after first use: the original wording — "Call close_session when you
are done working on the host" on top of a "one unit of work" session
definition — was read as per-task closure: an agent completed one or two
tasks of a larger request, closed, and fragmented the journal into pieces no
single comment could explain. The instruction now scopes the session to the
user's whole request and directs closure only at full fulfillment; the same
scope wording carries into the tool docstrings and the docs.

The requirement is deliberately a heuristic plus delegation ("You decide"):
"important change" has no crisp definition, and the journal stays useful
what/when/which-tool even when no comment ever arrives.

### 9. Tool surface: seven tools, verb-first, hierarchical reads

`start_session`, `close_session`, `list_sessions`, `get_session_record`,
`get_session_meta`, `get_session_comment`, `add_session_comment`. Verb-first
naming matches the codebase (`list_*`, `get_*`, `add_*`). Reads are
hierarchical and pay-as-you-go: `list_sessions` paginates per
query-conventions and marks the active session (it is the entry point for
sessions as a whole); `get_session_record(session)` is the entry point into
one session — lifecycle state plus call ids (tool, local time, finished) plus
comment ids (local time); `get_session_meta` returns one record's stored
payload uncapped ("hides nothing"); `get_session_comment` returns one comment
with the read tool's content modes. Ids are scoped by session in the reader
arguments — microsecond ids are unique in practice, but scoping is free and
removes any cross-session scan.

### 10. Configuration: `[paths] data`, default `/var/lib/mcp-gentoo`

The user framed `/var/lib/mcp-gentoo` as the daemon's data directory in
general — history is its first consumer — so the key is general (`[paths]
data`), not history-specific. The journal lives at `<data>/history`. A
wrong-typed or non-absolute value fails startup naming the key (the existing
config-validation pattern); the daemon creates the directory at startup.
Tests and the QEMU suite isolate through an env-var override,
`MCP_GENTOO_DATA_DIR`, mirroring `MCP_GENTOO_SYNC_PID_FILE`.

Alternatives considered: a history-specific `[history]` key (narrower than
the stated intent; every future data consumer would grow its own key).

### 11. The data directory joins the protected set automatically

Without this, `edit_file`/`delete_path` could rewrite journal entries and the
audit trail stops being evidence. The configured data directory joins the
effective protected set for file mutation tools — automatic, not removable
through configuration, following the configured path — while reads, listing,
and search stay open ("protection covers mutations, never reads"). The
session tools write the journal directly and are not file mutation tools, so
the protection does not touch them. The own-config-file rule is the
precedent for a dynamic runtime-derived protection.

## Risks / Trade-offs

- [Journal content includes file contents — `edit_file` records carry full
  parameters and results] → the exposure class matches debug logging: local,
  admin-owned, auto-protected from file tools; `docs/deployment.md` states it
  beside the debug-log secrets warning; the data directory is created with a
  restrictive mode.
- [The LLM may never call `add_session_comment`] → accepted degradation: the
  journal stays useful (what/when/which); the start text gives a heuristic;
  the `close_session` summary (N calls, M comments) nudges.
- [A journal write failure leaves a gap in the trail] → surfaced in the tool
  result and the log, never silent — a visible hole beats an invisible one.
- [Clock steps (NTP) could collide or reorder µs ids] → ids are assigned
  under the journal lock with a monotonic guard; a repeated value is
  impossible even if the clock steps backwards.
- [The admin repoints `[paths] data`] → the old journal path loses automatic
  protection; documented as an administration responsibility.
- [A gated handler forgets to call the shared helper] → the parameterized
  gate sweep exercises all 24 tools without a session; a missing gate fails
  the sweep, so drift cannot land silently.
- [BREAKING gate: existing mutation callers now need a session] → the refusal
  reason directs to `start_session`, so an LLM client self-corrects on the
  first refusal; called out in the proposal.
- [An unclosed session lapses into the next day's work merging journals] →
  impossible to merge: a fresh unclosed session refuses `start_session`
  (`session_already_active`), and a lapsed one is inert — new work starts a
  new session.

## Migration Plan

No existing data: the journal is new. Deployment touches are documentation —
`deployment/config.example.toml` gains the `[paths]` section, and
`docs/deployment.md` gains the data directory, its protection, and the
secrets-exposure note. Rollback is removal of the feature; the journal
directory stays behind as inert data with no schema dependency anywhere else.

## Open Questions

- Date-range filtering for `list_sessions` if a lifetime index grows
  unwieldy — pagination per query-conventions is the committed contract;
  filtering would be additive.
- Exact file modes for journal files — the restrictive default is an
  implementation choice; nothing in the specs fixes it.