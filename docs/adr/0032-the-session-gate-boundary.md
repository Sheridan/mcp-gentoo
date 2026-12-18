# 0032. The session-gate boundary: every host writer is gated and journaled

The session gate's domain was stated three ways and matched none of them.
The `query-conventions` requirement literally covered every tool that
mutates the host; the code gated only the enumerated mutators; and the docs
named the news read-state markers and the source extraction as ungated
exceptions justified by "changes nothing on the host" — a claim
[ADR 0015](0015-news-write-boundary.md) contradicts (news marking is a
persistent GLEP-42 state write under Portage's lock) and the extraction tool
contradicts (DISTDIR writes through the Portage fetch).
`get_config_update_draft` and `cancel_install` were ungated and unrecorded:
a cancellation left no record of the action itself, and cancelling a pretend
run — which carries no run record of its own — left no trace anywhere.

[ADR 0021](0021-session-audit-journal.md) committed to "every host mutation
runs inside a session" but left the boundary's exact domain to per-tool
readings. This change closes it: the domain is defined once, exhaustively,
in the `query-conventions` convention, and the code matches it.

What this commits to:

- **The domain is every host writer, by principle.** A tool that writes to
  the host refuses `no_active_session` when no session is active, and a
  successful write records its call in the session journal. The writer
  classes: the persistent configuration and lifecycle mutators ADR 0021
  already gated; the scratch writers — source extraction and
  config-update drafts, where the journal becomes the durable cleanup
  breadcrumb for temporary files; the news read-state marks; and run
  cancellation, so the history keeps the fact "the run started and was then
  cancelled" — including for pretend runs. Cancellation records in the
  caller's active session, not the run's: the journal is written into the
  live session, and the cancellation belongs to the current request.
- **The exceptions are exhaustive, and they write nothing.** The reads —
  listing, reading, searching — and the pretend starts, which merge nothing
  and change no state. The session tools themselves (`start_session`,
  `close_session`, the journal readers, `add_session_comment`) are the
  journal's own interface: they never appear as records in
  `tools_called.json`.
- **The gate order is one order.** When a tool checks more than one guard:
  the session gate first, then the sync guard, then the tool's own gates —
  and the start tool's slot claim stays last, so no refusal leaves the slot
  taken. A sync check that must run after the session gate lives in the
  handler body, not in a decorator: a decorator runs before the body and
  can never run after it.
- **Enforcement stays distributed and inline.** ADR 0021's rejection of the
  registration-time wrapper stands — the unit suites call handlers directly,
  and the success vocabulary is handler knowledge. "One shared path" means
  the shared `session_journal` API and the single convention text, not one
  call site.
- **Recording stays success-only, with the handler naming its vocabulary.**
  News marks and drafts record on `ok`; extraction records on `ok` and on
  `partial` — a partial extraction wrote files that still need cleaning,
  and the breadcrumb is the point; cancellation records on `cancelled`,
  while `no_active_run` records nothing. Refusals and failures record
  nothing, as always.

Superseded claims:

- The docs' "changes nothing on the host" rationale for the news markers
  and the source extraction — contradicted by ADR 0015's locked state
  writes and by the fetch path.
- The config-file-updates "require no session" sentence — the draft writes
  a file under the scratch root, and the tool is gated and journaled like
  every other host writer.

After this change ADR 0021's "every host mutation runs inside a session" is
literally true for every host writer.