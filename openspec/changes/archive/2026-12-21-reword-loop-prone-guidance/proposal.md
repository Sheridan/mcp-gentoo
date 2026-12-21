# Proposal

## Why

LLM clients working against this server fall into deliberation loops around
`close_session`: the instruction text and the tool descriptions demand closure
"only when that request is fully fulfilled" — an unfalsifiable criterion wrapped
in fear framing ("fragments the journal", repeated across three surfaces). A
model that cannot prove fulfillment re-evaluates the close decision endlessly
instead of acting; an observed transcript shows exactly this ("The request is
fulfilled. Let me close it. But actually, let me reconsider — is there anything
else the user might want? …" repeating for dozens of turns), including a
hallucinated extra step ("write the history file") seeded by the instruction's
file path.

An audit of every LLM-visible text — all ~107 tool descriptions, every
guidance/hint/reason string in tool results, and the manual-prompt files —
found the loop-prone wording concentrated in a few spots. The rest of the
corpus is healthy: refusal reasons are binary ("call start_session first, then
repeat this call"), the two-phase contracts route judgment to the operator
("present it to the operator and let them decide"), and the poll-loop guidance
names an authoritative source. This change fixes the remaining spots so the
whole surface gives the model decisive criteria instead of open-ended ones.

No environment constraints were discovered during exploration — this is a
wording-only change, verified against the repository texts rather than a host.

## What Changes

- Reword the `start_session` instruction text (`_INSTRUCTIONS`):
  - keep the whole-request scope (the fragmentation fix from design decision 8
    of `add-session-history` must not regress),
  - replace "only when that request is fully fulfilled" with an observable
    close trigger — about to report the request's completion — decided once,
    without re-verification,
  - state that recording is automatic and the client never writes journal
    files (kills the "write the history file" misread; drops the file path
    from the instruction),
  - state that a close followed by more work simply starts a new session —
    early closure is cheap and recoverable, which defuses the fear framing.
- Reword the `start_session` / `close_session` tool descriptions (docstrings)
  to the same trigger; first sentences stay unchanged, so the README tools
  catalog mirrors stay valid.
- Reword the extraction `cleanup_hint`: anchor the cleanup ask to an observable
  moment (reporting the extraction results) and state that leaving the
  directories is harmless — the same "decide once" shape, lower stakes.
- Drop "or wait for it to finish" from the `install_in_progress` refusal
  reason: an LLM client cannot wait; polling the status tool is the only
  executable action.
- Fix the garbled sentence in `tests/prompts/groups/session-history.md`
  scenario 2 ("while the first is still open state you are in").
- Sync `docs/session-history.md` with the new close criterion, and review the
  manual prompts that exercise the session tools (the `instructions` field is
  part of the response contract; prompts stay valid because they exercise
  behavior, not wording — verified, with the typo fix above).

This change introduces spec-level changes (two modified requirements below),
so it is not `skip_specs`. No tool is added, renamed, or removed, and no
argument or response shape changes — the `instructions` and `cleanup_hint`
fields keep their names and positions; their text changes.

## Capabilities

### New Capabilities

(none)

### Modified Capabilities

- `session-history`: the requirement "start_session opens the session and
  carries the annotation duty" prescribes the instruction text's close
  criterion ("`close_session` comes only when that request is fully
  fulfilled"). The criterion becomes the observable completion-report trigger,
  decided once, plus the automatic-recording statement and the
  new-session-after-close recovery.
- `package-source-extraction`: the requirement "Every successful extraction
  reports the cleanup obligation" prescribes the hint's timing anchor ("when
  the work is done"). The anchor becomes the observable report moment, and the
  hint states that leaving the directories is harmless.

## Impact

- Code: `src/mcp_gentoo/session_history.py` (`_INSTRUCTIONS`, the
  `start_session`/`close_session` docstrings, the `_INSTRUCTIONS` design note),
  `src/mcp_gentoo/source_extraction.py` (`build_cleanup_hint`),
  `src/mcp_gentoo/package_source_extraction.py` (the docstring mirroring the
  hint), `src/mcp_gentoo/install_state.py` (`INSTALL_IN_PROGRESS_REASON`).
- Tests: `tests/unit/test_session_history.py` asserts instruction substrings
  (session id, `add_session_comment`, `close_session`, "whole request") — all
  four survive the reword; `tests/unit/test_source_extraction.py` asserts
  "delete_path" and "/tmp" in the hint — both survive;
  `tests/integration/test_session_history.py` asserts tool names in the
  instructions — survive. No test behavior changes; wording assertions, if
  any tighten, are updated in the same change.
- Docs: `docs/session-history.md` (close-criterion wording); `tests/prompts/`
  review per the response-contract rule (session-history group typo fix;
  `global.md` scenario 18 unaffected).
- Conventions: logging, Portage access, packaging, deployment, and secrets are
  untouched. The tool-description convention (docstrings are the descriptions;
  first sentences mirror into the README catalog) is respected — first
  sentences stay, so no README regeneration is needed.