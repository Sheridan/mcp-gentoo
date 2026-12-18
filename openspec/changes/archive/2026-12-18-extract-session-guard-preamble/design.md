# Design

## Context

See proposal.md — Why. The state that shapes the approach:

- 36 identical session-gate sites in 16 tool modules; 39 `refusal()` sites
  in total, the other 3 being sites this design deliberately leaves inline.
- Handlers are a sync/async mix: `file_tools` (7 gated handlers, all async)
  and `package_source_extraction` (1 gated, async) are `async def`; the
  other 14 modules' gated handlers are plain `def`.
- Tools register through `tool_registry.register_tools` →
  `MCPServer.add_tool(fn, name=...)`. The installed SDK (system
  site-packages, Python 3.14) resolves each tool's input schema with
  `inspect.signature(fn)` — which follows `__wrapped__` — and classifies
  async-ness once at registration (`Tool.is_async`, dispatched as
  `await fn(**kw)` or `anyio.to_thread.run_sync(lambda: fn(**kw))`).
- `session_journal.record_mutation(..., session: str)` takes a non-optional
  session id; mypy runs strict.
- `tests/unit/test_mutation_gate.py` sweeps every gated tool by calling the
  handler functions directly, relying on "the gate is the first statement of
  every handler"; nine more test files assert `no_active_session` payloads,
  also via direct handler calls.
- The codebase has no behavioural decorators — every decorator in `src/` is
  a `@dataclass` family marker. The established idiom for a shared check is
  a small plain helper (`sync_state.guard_response()`, `require_page()`).

## Goals / Non-Goals

**Goals:**

- One place owns the session gate for gated tools: the check, the refusal
  payload, and the ordering guarantee (session gate first).
- A gated handler that needs the session value for its journal record gets
  it typed `str`, with no `None` narrowing at the call site.
- The conversion is behaviour-preserving to the letter: identical payloads,
  ordering, schemas, docstrings, and recording.

**Non-Goals:**

- No change to the gate's domain or ordering (ADR 0032 and the
  query-conventions spec own those; both stand untouched).
- No change to `record_mutation`'s contract or the journal format.
- No unification of the sites that are not the standard guard (the
  conditional pretend exemption, the graceful re-check, the post-work
  fetch, the inverted start guard, the state comparison).
- No ADR: the decorator is an implementation detail inside the boundary
  ADR 0032 already draws — domain and order do not move, and no existing
  convention is contradicted. The decisions below are the record.

## Decisions

### 1. A `session_gated` decorator, not a helper call

The issue's stated goal is that gated handlers "stop restating the
two-line check". Only a decorator achieves that; both helper shapes leave
the check restated at every site, just spelled differently.

Alternatives considered:

- **Tuple helper** (`require_session() -> tuple[str | None, dict | None]`,
  the issue's first example): the handler still writes unpack + check +
  return — three lines for three lines. Cosmetic; rejected.
- **Union helper with walrus** (`require_session() -> str | dict`, handler
  writes `if isinstance(session := ..., dict): return session`): two lines
  instead of three, zero new machinery, and the plainest code — the
  strongest alternative. Rejected because the check stays manual: a new
  gated tool can still omit or misplace it, the `str | dict` union makes
  every reader re-derive the protocol, and the handler still needs a
  narrowing step to obtain a `str` session for `record_mutation`. The
  decorator moves the protocol into one def-site marker and one typed
  accessor. Recorded here so the trade-off is revisitable: if the
  decorator's machinery (decision 3) proves heavier than expected in
  practice, the union helper is the documented fallback.

### 2. No parameter injection — a context-bound `active_session() -> str`

The issue's decorator sketch injects the session as a handler parameter.
That leaks: the SDK builds the input schema from `inspect.signature`, so a
`session` parameter would surface in every gated tool's schema (or fight
the SDK's Context-parameter resolution). The decorator therefore adds **no
parameters**. Instead it stores the validated id in a `ContextVar` for the
duration of the call, and handlers read it through
`active_session() -> str` — typed `str`, satisfying `record_mutation` and
mypy strict without narrowing or casts.

Why a contextvar is safe here: the wrapper sets it in its own frame and the
handler reads it inside that nested call — same stack, same context, under
both dispatch paths (`await` for async handlers, `to_thread.run_sync` for
sync ones; the set and the get happen on whichever thread the wrapper runs
on). The token is reset in `finally`, so no leakage across calls. The
accessor raises a clear `RuntimeError` when called outside a gate — a
programming error, not a runtime condition.

Alternative considered: re-fetching `current_session()` inside the handler
after the gate. Rejected — it returns `str | None` (mypy wall at
`record_mutation`), rescans the journal for a value the gate already read,
and reopens a lapse window the decorator has just closed.

### 3. One decorator, sync and async branches

`session_gated` dispatches on `inspect.iscoroutinefunction` and returns a
matching wrapper: `async def` wrapping `await fn(...)`, or `def` wrapping
`fn(...)`. Both wrappers carry `functools.wraps`, so `__wrapped__`,
`__doc__`, and `__annotations__` point at the original handler — the SDK
sees the untouched signature and the untouched async classification
(it precomputes both at registration). ParamSpec overloads preserve the
handler's exact signature for mypy strict on both branches.

The machinery is ~40 lines in one module. This is the first behavioural
decorator in `src/` — a deliberate departure from the plain-helper idiom,
accepted because the gate is cross-cutting policy (16 modules, one order
guarantee) rather than a local check, and the def-site marker is what makes
the convention impossible to miss in a new tool module.

### 4. The gate lives in `session_journal.py`

The decorator, the contextvar, and `active_session()` join
`current_session()` and `refusal()` in the module that already owns the
gate's inputs; handlers already import it, so no new dependency or import
cycle appears (`session_journal` imports no tool module). Naming:
`session_gated` reads as the marker it is; `require_session` was the
issue's sketch but suggests a call that returns a value, which this is not.

### 5. `_write_license` keeps its pipeline; its gate moves to the handlers

The four license write handlers delegate wholesale
(`return _write_license(...)`) with no validation before delegation, so the
decorator on each handler preserves the order exactly: session gate →
sync guard → adapter → shape → record. The helper loses its two-line gate
and keeps the sync guard and pipeline; its docstring loses the gate step
and names the decorator as the gate's owner.

### 6. The inline survivors, and why each stays

- `package_install._prelaunch`: the gate is conditional (`not pretend` —
  a pretend run changes nothing and needs no session) and shares a helper
  with the sync and jobs gates. A blanket decorator would gate pretend runs
  too — a behaviour change. Stays inline; the comment already explains the
  exemption.
- `package_uninstall.handle_uninstall_packages_check` /
  `handle_uninstall_packages`: their gates sit **after** argument
  validation (pagination, mode, atom, set checks return `invalid_page` /
  `invalid_target` / `invalid_atom` / `invalid_set` first). Decorating
  would hoist the session gate above validation and flip which refusal wins
  when both apply — an observable change the issue does not ask for. Both
  stay inline, each gaining a comment naming the decorator as the standard
  form and the validation-first order as the reason it does not apply.
- `session_history.handle_start_session`: inverted guard — refuses when a
  session **is** active. Not the pattern.
- `package_install._start`'s post-gate re-check and
  `handle_uninstall_packages_check`'s post-work fetch: not gates (one logs
  a lapse and continues; one records if a session exists and reports the
  audit gap if not). Untouched.

## Risks / Trade-offs

- [SDK upgrade changes signature or dispatch resolution] → The wrapper adds
  only `__wrapped__` semantics — the same mechanism the SDK's own tool
  decorator relies on. Mitigation: a registration test asserts a decorated
  handler's resolved schema equals the undecorated handler's, so any drift
  fails `make check` rather than shipping.
- [Contextvar leaks between calls or threads] → Token reset in `finally`;
  the value is set and read within one call stack. Mitigation: a test runs
  two sequential gated calls with different sessions and asserts each sees
  its own.
- [Sync/async branch mistyped — a sync wrapper on an async handler (or
  vice versa) breaks dispatch] → `iscoroutinefunction` dispatch plus
  decorator tests on both handler kinds; the mutation-gate sweep exercises
  the async `file_tools` handlers for real.
- [`active_session()` called outside a gate raises in production] → Only
  reachable from a handler that forgot `@session_gated`; the RuntimeError
  message names the decorator. The conversion tasks decorate every site the
  sweep enumerates, and the sweep stays green.
- [A future gated tool forgets the decorator] → Same exposure as before
  (forgetting the three lines), with the marker now visible at the def
  site; the sweep's `GATED_TOOLS` list remains the backstop. Not worsened.
- [The two inline uninstall gates drift from the decorated form over time]
  → Each carries a comment naming the standard form and its exception
  reason; the query-conventions spec still owns the behaviour.

## Migration Plan

No deployment, data, or client-facing migration: the daemon restarts with
the new code and every tool behaves identically. Rollback is a revert of
the commit.

## Open Questions

None. The decorator name, the accessor name, and the module placement are
recorded as decisions above; none of them changes the specs, the approach,
or the task breakdown.