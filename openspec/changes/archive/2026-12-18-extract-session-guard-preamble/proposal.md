# Proposal

## Why

The session-gate preamble — `session = session_journal.current_session()`
followed by `if session is None: return session_journal.refusal()` — is
restated 36 times across 16 tool modules (GitHub issue #14; a 17th module,
`package_uninstall`, carries the guard in a form this change deliberately
leaves inline). The query-conventions spec already declares the gate "one
shared convention defined here, not restated per tool," so the codebase
restating the check in every gated handler works against its own spec: a
gate that drifts — a reordered check, a missed refusal payload — can only
be caught by sweeping every module, and the handlers that need the session
value for their journal record restate the check *and* thread the value
through by hand.

## What Changes

- Add a `session_gated` decorator to `session_journal`: it runs the session
  gate before the handler body, refuses with the uniform `refusal()` payload
  when no session is active, and publishes the validated session id through
  a context-bound accessor `active_session() -> str` for the handler's
  journal record. Sync and async handlers are both supported; the decorator
  adds no parameters, so tool schemas are untouched.
- Convert the 35 handler-top guards in 15 modules to `@session_gated` plus
  a typed `active_session()` fetch, and move the inline gate of
  `package_licenses._write_license` onto the four license handlers it serves
  (16 modules touched in total).
- Leave the non-standard sites inline, each with a comment saying why: the
  conditional pretend exemption in `package_install._prelaunch`, the two
  `package_uninstall` handlers whose gate follows argument validation
  (hoisting the gate above the validation would change which refusal wins),
  and `session_history.handle_start_session`'s inverted guard. The graceful
  session re-check in `package_install._start` and the post-work session
  fetch in `handle_uninstall_packages_check` are not gates and stay as they
  are.
- Pure refactor with zero observable behavior change: identical refusal
  payloads, gate order (session gate still precedes the sync guard and every
  tool-specific gate), tool schemas, docstrings, and journal recording.
  This introduces no spec-level behavior — the change sets `skip_specs`.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

None. The query-conventions session-gate requirement describes behavior
this change preserves exactly; the refactor moves where the convention is
written in code, not what the code promises. No requirement changes, so no
delta spec is created (`skip_specs: true` in `.openspec.yaml`).

## Impact

- `src/mcp_gentoo/session_journal.py`: the `session_gated` decorator, the
  contextvar behind `active_session()`, and their unit tests.
- 16 tool modules under `src/mcp_gentoo/`: 36 call-site conversions,
  roughly 70 lines of restated preamble removed.
- `tests/unit/test_mutation_gate.py`: the sweep calls handlers directly and
  must stay green untouched — the decorator is part of the handler, so the
  refusal direction is unchanged. Its "the gate is the first statement"
  docstring property gets a wording touch (the gate is now the wrapper's
  first act). New decorator tests cover sync and async handlers,
  gate-before-body ordering, refusal payload identity, and
  `active_session()` outside a gate.
- No MCP tool is added, renamed, or removed, and no argument or response
  contract changes: `tests/prompts/` and the README tools section need no
  update.
- No convention is touched: logging, Portage access, packaging, deployment,
  and secrets are unaffected.
- Environment constraint verified against the installed SDK (system
  site-packages, Python 3.14): tool signatures resolve through
  `inspect.signature`, which follows `__wrapped__`, and async-ness is
  classified at registration — a `functools.wraps` decorator that adds no
  parameters leaves both untouched, so tool schemas and dispatch are
  unchanged.