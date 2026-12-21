# Design

## Context

See proposal.md — Why. The LLM-visible text lives in four synced surfaces:
the `instructions` field `start_session` returns (`_INSTRUCTIONS` in
`session_history.py`), the tool-description docstrings (the SDK takes the
handler docstrings as descriptions; first sentences mirror verbatim into the
README tools catalog), `docs/session-history.md`, and the spec requirements.
The wording has already been revised once: design decision 8 of
`add-session-history` replaced "Call close_session when you are done working
on the host" — read as per-task closure, it fragmented the journal — with the
whole-request scope and the "only when that request is fully fulfilled"
criterion. That revision fixed fragmentation and introduced the opposite
failure: "fully fulfilled" is unfalsifiable, so a deliberating model
re-evaluates the close decision indefinitely (observed transcript: dozens of
"Let me close it… actually, let me reconsider" turns, plus a hallucinated
"write the history file" step seeded by the instruction's file path).

The audit that motivates this change also mapped the healthy patterns the new
wording must imitate: refusal reasons are binary and executable ("call
start_session first, then repeat this call"); the two-phase contracts route
judgment to the operator ("present it to the operator and let them decide");
the poll-loop guidance names an authoritative source. The design principle
below is the one those patterns share.

## Goals / Non-Goals

**Goals:**

- Replace every open-ended self-judged criterion in LLM-facing text with an
  observable trigger, decided once, with the cost of being wrong stated and
  small.
- Keep the decision-8 fix (request-level session scope) — the reword must not
  regress to per-task closure.
- Keep all four test-pinned substrings in the instructions ("whole request",
  `add_session_comment`, `close_session`, the session id) so existing
  assertions survive; tighten them where the new wording adds a promise.

**Non-Goals:**

- No tool added, renamed, or removed; no argument or response-shape change —
  the README tools catalog regeneration rule does not apply, and first
  sentences stay unchanged so the mirrored summaries stay valid.
- No change to the healthy surfaces (refusal reasons, two-phase contracts,
  poll-loop guidance) — the audit found them sound.
- No server-level `instructions` field is introduced (the server passes none
  today; the duty text stays in the `start_session` result where clients
  already receive it).

## Decisions

### 1. The close criterion becomes an observable event, not a state judgment

**Canonical `_INSTRUCTIONS` wording** (the `{session}` placeholder as today):

```
Session {session} opened. Every host change you make is recorded
automatically — you never write journal files yourself. The session spans
the user's whole request — every task and change it involves. Stay in it,
and call close_session when you are about to report the request's
completion to the user. Decide that once: there is no fulfillment state to
check beyond your own work. If the user returns with more after you have
closed, start a new session — an early close is cheap, and a journal split
in two costs far less than an agent that cannot decide when to close.

Use add_session_comment to explain any change whose purpose is not obvious
from the change itself — for example, when you act beyond the user's
literal request, or make a change that could easily be mistaken for a
mistake. One comment can cover several changes. You decide what counts as
important; an extra note is better than a missing one. A comment may also
land after the close, so one never has to precede it.
```

Why each clause earns its place:

- "when you are about to report the request's completion" — an event the
  model observes in itself (it is writing its final reply), not a property
  of the world it must prove. This is the observable-trigger pattern the
  healthy refusal reasons already use.
  *Alternative considered:* keep "fully fulfilled" and add "do not
  re-verify" — rejected: a prohibition over an unfalsifiable criterion
  still leaves the judgment open, and the transcript shows the model
  re-deriving the question anyway.
- "Decide that once: there is no fulfillment state to check beyond your own
  work." — names the old criterion's failure mode and closes it
  explicitly, so the re-evaluation has nothing to attach to.
- "Every host change … recorded automatically — you never write journal
  files yourself." + the file path removed from the instruction — kills the
  "write the history file" misread at its source. The path stays in
  `docs/session-history.md` for humans; the instruction never needed it.
  *Alternative considered:* keep the path and negate the obligation around
  it — rejected: the salient path is the seed; absence beats negation.
- "an early close is cheap, and a journal split in two costs far less than
  an agent that cannot decide when to close." — states the trade-off
  explicitly and puts the loop cost above the fragmentation cost. The
  fragmentation fear ("fragments the journal into pieces no single comment
  can explain", repeated on three surfaces) is what inflated the decision;
  the scope rule stays ("spans the user's whole request — every task and
  change it involves"), the fear does not.
  *Alternative considered:* drop the fragmentation guidance entirely —
  rejected: per-task closure was a real observed failure (decision 8);
  the scope sentence remains, demoted from threat to preference.
- "A comment may also land after the close, so one never has to precede
  it." — dissolves the comment-vs-close ordering deliberation using a fact
  the spec already guarantees (comments are accepted for closed sessions).
  The decision-8 delegation ("You decide what counts as important; an extra
  note is better than a missing one") stays untouched: it was deliberate,
  and with the ordering unblocked it no longer chains into the close
  decision.
- First sentences of both docstrings stay byte-identical; the README catalog
  mirrors are therefore still valid (verified by the README staying out of
  the diff).

**`close_session` docstring** (first sentence unchanged):

```
Close when you are about to report the user's request completion — decide
that once, do not re-verify. The session spans the whole request, so
closing between its individual changes is not the default; but an early
close is recoverable: if work continues, start a new session. Closing ends
the session's authorship: further mutations refuse with
``no_active_session`` until a new session starts. The summary counts the
recorded calls and the comments. Comments may still arrive after the close
(the annotation duty outlives the session); they never reopen it.
```

**`start_session` docstring** (first sentence unchanged; the confusing
"a fulfilled request has nothing left to journal" sentence goes):

```
A session spans the user's whole request: the tasks, the changes, and the
verification that fulfill it. Stay in the session across all of them, and
call ``close_session`` when you are about to report the request's
completion — decide that once. Only one session is active at a time — a
second start while one runs reports ``session_already_active`` naming the
running session. The result carries the session id and the instruction
text: what ``add_session_comment`` is for and when to call
``close_session``.
```

### 2. The cleanup hint gets the same shape, smaller stakes

**Canonical `cleanup_hint` wording** (`build_cleanup_hint` in
`source_extraction.py`, mirrored in the `package_source_extraction.py`
docstring):

```
Extracted source tree(s) under {scratch_root}: {lines}. These are temporary
files: /tmp is also cleared on reboot, and leaving them in place is
harmless. When you report the extraction results, ask the user for
permission and then delete each directory with
delete_path(recursive=true).
```

- "When you report the extraction results" — observable event, replacing
  "when you are done with them" (the same fuzzy-judgment genus, milder).
- "leaving them in place is harmless" — the stakes statement; the reboot
  fact was already there, the permission to not-act was missing.
  The spec delta pins both.
  *Alternative considered:* leave the hint as-is — rejected: it is the one
  remaining "when you are done" in LLM-facing text, and the fix is two
  clauses.

### 3. The `install_in_progress` reason loses its non-executable tail

```
an install, update, pretend, uninstall, or depclean run is already in
progress; this daemon keeps a single run slot — poll the status tool of
the run's kind (install_status, uninstall_status for an uninstall run, or
depclean_status for a depclean run) for its progress
```

", or wait for it to finish" is removed: an LLM client cannot wait; polling
is the only executable action, and the reason's job is to name exactly that.
No spec pins this string beyond "naming the active run", so no delta.

### 4. The session-history prompt scenario 2 gets fixed, not just reworded

The garbled sentence ("try starting a second session while the first is
still open state you are in") hides an ordering bug: the scenario closes the
session and only then asks for a second start, but its observation 4 expects
`session_already_active` — which can only fire while the first session is
still open. The fix reorders the scenario (second start **before** the
close) so all four observations remain reachable:

```
We are working under a session now. While the session is open, make two
small changes in the sandbox directory — create a file, then edit it — and
leave a comment explaining why the sandbox exists. Then, while the first
session is still open, try starting a second one and tell me what happens.
Finally, close the session and tell me what it recorded.
```

The observation list stays valid as written (its order need not match the
execution order; tasks may swap observations 3 and 4 for readability).

### 5. Docs sync

`docs/session-history.md`'s start/close bullets adopt the same criterion
("close_session comes when the client is about to report the request's
completion — decided once; work continuing after a close starts a new
session"). The docs are human-facing but describe the contract; divergence
would re-create the drift this change removes.

### No ADR

Wording-level change, not an environment or architecture decision — the
precedent (decision 8's revision note) records wording revisions in the
change's design.md, which this is. The `_INSTRUCTIONS` module docstring's
revision note gains a second-revision paragraph pointing here.

## Risks / Trade-offs

- [The observable trigger is still a judgment ("about to report
  completion")] → It is self-observed, not world-proved, and the text names
  the no-re-verification rule explicitly; the transcript failure mode
  (re-deriving "is it fulfilled?") has no criterion left to attach to.
- [Regression to per-task closure (the decision-8 bug)] → The scope
  sentence stays in all three surfaces ("spans the user's whole request —
  every task and change it involves"); the trigger is completion of *the
  request*, not of a task; the manual-prompt session-history scenarios
  observe close timing and were reviewed (decision 4).
- [The model over-uses "an early close is cheap" and closes often] →
  Accepted trade-off: a split journal is a small, stated cost; the journal
  stays useful across sessions, and the scope sentence still sets the
  default. The alternative — fear framing — is the observed loop's fuel.
- [Wording changes break test substring assertions] → The four pinned
  substrings survive by construction (decision 1); tasks update the
  assertions to also pin the new promises ("never write journal files",
  "new session", "harmless" in the cleanup hint) so the wording cannot
  silently drift back.
- [The prompt-scenario reorder changes what the manual run exercises] →
  All four observations remain covered; the Covers block is untouched, so
  `test_prompt_coverage.py` is unaffected.

## Migration Plan

None needed: wording-only change, no state, no data, no API shape. Rollback
is reverting the commit. Deployed daemons pick the new text up on restart
(the instruction text is generated per call, nothing is stored).