# 0021. The session audit journal: gated mutations, durable records

mcp-gentoo mutates the Gentoo host as root through ~24 mutation tools across
eight registry modules, and until `add-session-history` nothing durable
recorded what was changed, when, or why. The stderr log (ADR 0002) is an
operational trace: not organized by a unit of work, carrying no reasons, not
meant to be read back. The session-history journal records every successful
mutation with its parameters and result, groups them into sessions — one
session per user request — and lets the LLM annotate a session with the
purpose behind its changes.

The gate and the recording duty are one shared convention, defined once in
the `query-conventions` capability — "not restated per tool," the
`sync_in_progress` precedent — and implemented by a shared helper the gated
handlers call: entry check, refuse `no_active_session`; success exit, one
journal entry.

What this commits to:

- **Every host mutation runs inside a session.** `start_session` opens one;
  only one session is active at a time — a second start refuses
  `session_already_active`; `close_session` closes it — at the fulfillment
  of the user's whole request, not after individual changes; a session
  lapses 24 hours after its last write. Outside a session, every mutation
  refuses with `no_active_session` — the reason directs the caller to start
  one.
- **The helper is called from the handlers, not wrapped around
  registration.** The unit suites call handlers directly — a registration
  wrapper would leave every existing mutation test bypassing the gate — and
  success is handler knowledge: the success vocabulary differs per family
  (`ok`, `switched` for `set_profile`, `activated` for
  `set_toolchain_version`), so each handler names its own success status to
  the recorder.
- **Recording is success-only.** The journal answers "what changed", not
  "what was tried": refused and failed calls record nothing. A successful
  mutation whose journal write failed stands — the response reports the
  audit gap and the server logs a warning; a broken trail is visible, never
  silent.
- **`finished` means concluded, not succeeded.** A mutation that returns
  before its work completes (`sync_repository`) records `finished: false`
  with its immediate result; `sync_status` finalizes it in place — exactly
  once, the journal's own flag being the dedup guard — when it first observes
  the outcome. A clean failure concludes too, with the failure in `result`;
  a daemon death before any observation leaves `finished: false` — the
  visible crash signal the two failure modes must not share.
- **Liveness derives from the journal alone.** A session is active only when
  its directory is the most recent by id, is unclosed, and its newest file
  was modified within 24 hours; a restart adopts the most recent qualifying
  session. Nothing keys on create time, which the host does not expose
  reliably (verified: `os.stat` has no `st_birthtime`, and `st_ctime` is
  inode-change time). Directory ids are sortable timestamps —
  `<YYYY.MM.DD>/<HH.MM.SS.mmm>`, sessions nested one level deep so no
  directory listing grows without bound, milliseconds zero-padded — so
  lexicographic order equals chronological order, and a human reads the
  timeline with the service broken.
- **Comments are session-level and ungated.** One reason usually covers a
  whole request, not one call; the duty outlives the session (a comment lands
  in a closed session without reopening it), and every comment is its own
  file, so parallel writers cannot interleave inside one.

Rejected alternatives:

- **Per-call record files** — the original shape; precise, but a comment
  cannot group a request's work, which is the question the journal exists to
  answer.
- **Per-second batch directories** — wall-clock boundaries are arbitrary: a
  burst crossing a second splits, unrelated calls sharing one glue together,
  and the shared JSON file invites write races.
- **Multiple concurrent sessions** — a mutation tool could not choose which
  journal to write, and every reader address becomes ambiguous.
- **A registration-time wrapper for the gate** — bypassed by the direct
  handler calls the unit suites make, and blind to per-tool success.
- **Recording attempts and refusals** — pollutes the unit of meaning; the
  stderr log already carries "what was tried".