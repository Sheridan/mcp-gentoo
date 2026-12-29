# Session history

The journal answers one question for the whole life of the host: **what
changed on it, when, and why?** Every successful host mutation is recorded
with its parameters and result, grouped into sessions — one session per
user request — and annotated with the LLM's comments on the purpose behind
the changes. The formal requirements live in the `session-history` capability
spec; the shared gate-and-record convention lives in
[Query conventions](query-conventions.md); the two load-bearing decisions
are [ADR 0021](adr/0021-session-audit-journal.md) (the gated journal) and
[ADR 0022](adr/0022-data-directory-and-automatic-protection.md) (the data
directory and its automatic protection).

## The gate: mutations run inside a session

Every host mutation runs inside a session. The mutation tools — the
filesystem mutators, the USE-flag, package-set, keyword, and mask
configuration writers, the profile switch, the repository writers, and the
toolchain activation — refuse `no_active_session` unless a session is
active. This is one shared convention defined once in query-conventions,
not restated per tool, and the refusal reason directs the caller to
`start_session`. Reads, the news read-state tools, and the source
extraction are not host mutations and are not gated.

One session is active at a time: a second `start_session` while one runs
refuses `session_already_active`, naming the running session. The refusal
carries a bounded **recall digest** of that session (ADR 0039): the eight
newest recorded calls (tool, local time, `finished` flag), the total record
count, and — when the session's newest finished record carries one — an
interrupted run's kind, targets, time, and recovery line inline. An active
session at `start_session` time is the sign the client lost its context
(restart, new conversation), so the refusal states the choice — continue
under the session, or `close_session` and start fresh — and points at
`get_session_record` / `get_session_meta` for the full picture.

## Lifecycle and liveness

- `start_session` opens the session: the session directory is created, and
  the result carries the id and the instruction text — the session spans
  the user's whole request, the recording is automatic (the client never
  writes journal files), and `close_session` comes when the client is about
  to report the request's completion — decided once, not re-verified.
- `close_session` closes the session and returns the summary: the recorded
  call count and the comment count. The session spans the whole request, so
  closing between its individual changes is not the default — but an early
  close is recoverable: work continuing after a close starts a new session.
- A session **lapses** 24 hours after the modification of its newest file.
  Liveness derives from the journal alone: a session is active only when
  its directory is the most recent by id, carries no close time, and its
  newest file was modified within the window.
- A **restart** adopts the most recent qualifying session — nothing beyond
  the directory itself is needed, and the trail survives a daemon restart.
- Sessions nest as `<YYYY.MM.DD>/<HH.MM.SS.mmm>` beneath the journal root —
  the local start datetime with zero-padded milliseconds, and the id is the
  directory's relative path. A human reads the timeline with the service
  broken, lexicographic order equals chronological order, and the
  millisecond component keeps a close-and-restart within one second from
  colliding. Nothing keys on create time, which the host does not expose
  reliably.
- A comment written into an older closed session never makes it active
  again.

## What the journal holds

```text
<data>/history/
  2026.12.14/
    14.30.05.123/
      session.json          started_at / closed_at (epoch microseconds)
      tools_called.json     the records, keyed by record id
      1765718405123456.md   one file per comment
```

Every successful mutation appends one record to the active session's
`tools_called.json`: a unique epoch-microsecond id (assigned under the
journal lock with a monotonic guard), the tool name, the call parameters,
the tool result as returned — never capped — and the `finished` flag.
Refused and failed calls record nothing: the journal answers "what
changed", not "what was tried". A successful mutation whose journal write
failed stands — the result reports the audit gap and the server logs a
warning; a broken trail is visible, never silent.

`finished` means **concluded**, not succeeded. A mutation that returns
before its work completes records `finished: false` with its immediate
result, and the component owning the work finalizes it — exactly once, the
flag being the dedup guard: the runner of an installation or uninstallation
run at the run's end, polled or not; `sync_status`, when it first observes
the outcome of a sync. A clean failure concludes too, with the failure in
the result; a daemon death before finalization leaves `finished: false`,
the visible crash signal the two failure modes must not share.

Comments are session-level: one reason usually covers a whole request, not
a single call. `add_session_comment` appends a comment file — a local-time
header and the text — and accepts comments for closed sessions: the duty
outlives the session.

## Configuration and protection

The journal lives under the daemon's data directory: `[paths] data`,
default `/var/lib/mcp-gentoo` — the history root is `<data>/history`
([Deployment](deployment.md), ADR 0022). The daemon creates the directory
at startup, root-only. The data directory joins the filesystem protection
model automatically: file-tool mutations under it refuse `protected_path`
— the descendant walk covers it too, so a recursive delete of an enclosing
directory refuses whole — while reads, listing, and search stay open. The
protection cannot be removed through configuration: the journal cannot be
rewritten through the tools that record into it. `MCP_GENTOO_DATA_DIR`
overrides the configured directory — the test-isolation seam the suites
use.

Journal records carry file content — an `edit_file` record carries the
edit — so the directory holds secrets-class data, the exposure class the
debug log tier already carries; [Deployment](deployment.md) states it
beside that warning.

## The tools

### Lifecycle and annotation

| Tool | Arguments | What it returns |
|---|---|---|
| `start_session` | — | The session id and the instruction text; refuses `session_already_active` while one runs. |
| `close_session` | — | The summary counts; refuses `no_active_session` with none active. |
| `add_session_comment` | `session`, `text` | The comment id; `invalid_comment` on empty text, `not_found` on an unknown session; accepted for closed sessions. |

### Reading

| Tool | Arguments | What it returns |
|---|---|---|
| `list_sessions` | `offset`, `limit` | The index — id, local start time, state (`active`, `closed`, `lapsed`, or `unreadable` for a session whose journal files cannot be read), record and comment counts — paginated, most recent first, the active session marked. |
| `get_session_record` | `session` | The entry point into one session: lifecycle state, the call records with ids, tool names, and local times, and the comments with ids and times. |
| `get_session_meta` | `session`, `record` | One record's full stored payload — tool, parameters, result — uncapped. |
| `get_session_comment` | `session`, `comment`, `mode`, `lines`, `start_line` | One comment with the read tool's content modes: whole, head and tail lines, or a middle range. |

Unknown session, record, or comment ids report `not_found`; the readers
take the ids session-scoped, so an id never resolves across sessions.
Arguments outside the query-conventions domains refuse with a status:
`invalid_page` for `list_sessions`' pagination, `invalid_chunk` for
`get_session_comment`'s read-window arguments (`mode`, `lines`,
`start_line`).