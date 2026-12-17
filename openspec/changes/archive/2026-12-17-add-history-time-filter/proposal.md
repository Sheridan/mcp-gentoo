# Proposal

## Why

The history tools answer "what happened, ever" — a client asking "what was
installed in the last day?" or "what happened between these two dates?" has
to pull the whole timeline and filter client-side, and `total` then counts
the entire log, not the question asked. The emerge log is the host's whole
package history (the reference host's spans March 2022 → December 2026), so
recency is the most common lens and belongs in the tool contract.

This change introduces spec-level behavior: a new requirement on the
`package-history` capability (not pure tooling — `skip_specs` does not apply).

## What Changes

- Add three optional parameters to both `package_install_history` and
  `package_uninstall_history`:
  - `since` / `until` — ISO-8601 timestamps bounding the window (absolute
    period);
  - `last` — a relative duration (`s`/`m`/`h`/`d`, e.g. `7d`, `36h`) meaning
    "the window ending now": its lower bound resolves to the moment of the
    call.
- New refusal status `invalid_time` with a reason: an unparseable value,
  `since` after `until`, or `since` combined with `last`.
- The response gains a `window` key echoing the resolved bounds (additive —
  no existing key changes meaning, so this is not breaking; all new
  parameters default to "no bound", preserving the query-conventions rule
  that omitted filters yield the full result set).
- The window applies before pagination: `total` counts entries inside it,
  sorting and paging are unchanged.
- Docs (`docs/package-history.md`) gain the new arguments, the `window`
  response key, and the documented limits (date-only `until` semantics,
  failed entries whose start precedes the window).
- Prompt tour review: `tests/prompts/groups/package-history.md` exercised
  argument changes, so per the `openspec/config.yaml` tasks rule it gets a
  review/update task.

Not changed: no tool is added, renamed, or removed (no README tools-section
regeneration; the docstring first sentences stay verbatim), no Portage
surface is touched (timestamps come from the log's own epoch prefixes, no
tree query), logging, packaging, deployment, and secrets are untouched.
The only shared convention affected is query-conventions: the response
vocabulary grows `invalid_time`, scoped to this capability rather than
promoted there (YAGNI — no other tool filters by time yet).

## Capabilities

### New Capabilities

(none)

### Modified Capabilities

- `package-history`: new requirement — the optional `since`/`until`/`last`
  time-window parameters filter both tools' timelines, with `invalid_time`
  refusals, inclusive bounds, call-time resolution of `last`, and the
  resolved `window` echoed in the response.

## Impact

- `src/mcp_gentoo/package_history.py` — argument parsing, window filtering,
  `invalid_time` refusals, `window` response key, handler docstrings.
- `openspec/specs/package-history/spec.md` — new requirement (via delta).
- `docs/package-history.md` — argument and response tables, limits.
- `tests/unit/test_package_history.py` — parsing, bounds, conflicts,
  composition with the atom filter and pagination; existing response-shape
  assertions updated for the additive `window` key.
- `tests/integration/test_package_history.py` — window scenarios against
  the VM's real log (QEMU suite).
- `tests/prompts/groups/package-history.md` — review/update task.

Environment constraints, verified rather than assumed:

- emerge.log lines carry epoch-second prefixes (verified against the
  reference host's live log and the Portage 3.x source during
  `add-package-history`), so the window filter is a post-parse integer
  comparison — scan cost is unchanged (the 13.7 MB reference log parses in
  well under a second).
- The project requires Python ≥ 3.12 (`pyproject.toml`), where
  `datetime.fromisoformat` accepts the `Z` suffix and UTC offsets natively —
  the stdlib parser suffices, no new dependency.