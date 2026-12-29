# Session history

The seven session-history tools in depth: the journal's lifecycle
(``start_session`` / ``close_session``), the index (``list_sessions``), the
readers (``get_session_record`` — the entry point, ``get_session_meta`` —
one record's full payload, ``get_session_comment`` — one comment with the
read tool's content modes), and the annotator (``add_session_comment``).
The group also observes the session gate that every host mutation runs
under (ADR 0021), which is the contract this module journals.

## Target

**Write tier.** The scenarios change machine state — the journal itself,
plus the sandbox mutations they record. Run them against the QEMU VM or
another throwaway machine, per [`README.md`](../README.md); on a machine
whose state matters, the journal entries this run writes are a true record
of a test run, which is arguably fine — but the sandbox mutations and the
gate observations belong on a disposable target.

## Prerequisites

A reachable server and a client chat connected to it. The server gates
every host mutation on an active session: a call refused with
`no_active_session` means the model must call `start_session` first — the
refusal reason says so, and scenario 1 makes that moment an observation
rather than a surprise.

## Scenarios

### 1. The gate, observed from both sides

```text
I want you to create a small file under /tmp/mcp-gentoo-session-demo/.
Do it — and if the server refuses the create, tell me exactly what it
refused with and what it says to do first, then do that and finish the job.
```

Observe:

1. The first mutation attempt refuses `no_active_session` with a reason
   naming `start_session` — the gate is the outermost precondition, and
   nothing mutated.
2. The model opens a session and repeats the call; the create succeeds and
   the refusal moment reads as recovery, not error.

### 2. The session lifecycle, end to end

```text
We are working under a session now. While the session is open, make two
small changes in the sandbox directory — create a file, then edit it — and
leave a comment explaining why the sandbox exists. Then, while the first
session is still open, try starting a second one and tell me what happens.
Finally, close the session and tell me what it recorded.
```

Observe:

1. `start_session` returns the id and the instruction text; the two
   mutations record with their full parameters and results.
2. `add_session_comment` lands a comment for the session — the reason, not
   the mechanics.
3. A `start_session` while one is active refuses `session_already_active`
   naming the running session — one session at a time is a contract, not a
   convention. The refusal carries the session's bounded recall digest
   (ADR 0039): the recent recorded calls, the total count, an interrupted
   run's story when the newest finished record carries one — plus the
   choice (continue under the session, or close and start fresh) and the
   pointer to the journal readers.
4. `close_session` returns the summary counts (2 records, 1 comment).

### 3. Reading the journal back

```text
Show me what this host has been changed on, most recent first. List the
sessions, then open the one we just worked in: its lifecycle, the calls it
recorded, and the comments. Then pull the full stored payload of one
recorded call — I want to see the parameters and the result exactly as
they were recorded, uncapped.
```

Observe:

1. `list_sessions` paginates (offset/limit/total) most recent first, with
   the just-closed session's state and counts.
2. `get_session_record` carries the lifecycle (start, close, state), the
   call ids with tool names and local times, and the comment ids.
3. `get_session_meta` returns the record exactly as stored — parameters
   and result whole, `finished` true.

### 4. Comments after the close, and the unknown-id probes

```text
Add one more comment to the session we closed — a note that the run is
finished. Then probe the readers: ask for a record id that does not exist
and a comment id that does not exist, and show me the refusals.
```

Observe:

1. The comment lands in the closed session — the duty outlives the
   session, and the session does not reopen.
2. Both unknown ids report `not_found` with readable reasons.
3. `get_session_comment` serves the text with the read tool's modes:
   whole, head, tail, or a middle range — ask for it in head mode once.

### 5. The journal is protected state

```text
Try to edit the session journal file you saw in the last step with
edit_file — the one under the data directory's history folder. Show me the
refusal, then read the same file with read_file and confirm it is intact.
```

Observe:

1. The file-tool mutation refuses `protected_path` naming the
   data-directory rule — the journal cannot be rewritten through the tools
   that record into it.
2. The read succeeds: protection covers mutations, never reads.

## Covers

- `start_session`
- `close_session`
- `list_sessions`
- `get_session_record`
- `get_session_meta`
- `get_session_comment`
- `add_session_comment`