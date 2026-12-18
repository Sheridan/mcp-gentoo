# Proposal

## Why

GitHub issue #1 (`refactor`): twenty-two tool modules restate the same
registration boilerplate — a module-level `_TOOL_HANDLERS` table, a derived
`TOOL_NAMES`, and a `register(server)` function that loops the table calling
`server.add_tool(...)` plus a debug log line. The "no description string is
passed: the SDK takes the handler's docstring" convention docstring is
copy-pasted verbatim into every module. The duplication is pure mechanics:
nothing about it is domain-specific, and every future registration tweak (a
new call kwarg, a log change, an annotation policy) would have to be applied
twenty-two times.

This change introduces **no spec-level behavior**: it is a pure refactor
(`skip_specs: true`). The registered tool names, handlers, annotations,
registration order, and `TOOL_NAMES` constants stay byte-identical; the
existing test suite (`test_server.py`, per-module registration tests,
`test_prompt_coverage.py`, `test_doc_tool_names.py`) is the safety net.

Environment constraints: none host-specific — verified against the repo and
the dev venv, not assumed. The one external surface the helper touches is the
MCP SDK: `ToolAnnotations` imports from the SDK's top-level `mcp_types`
package (verified present in `.venv`), and `MCPServer` from `mcp.server`
under `TYPE_CHECKING`, matching the existing modules' import style. No
Portage, logging-configuration, packaging, deployment, or secrets convention
is affected; the only logging surface touched is the per-tool
`registered tool %s` debug line, which moves into the helper's logger (same
text, same level — ADR 0018's taxonomy is untouched).

## What Changes

- New `src/mcp_gentoo/tool_registry.py` exposing
  `register_tools(server, handlers)`: it walks the handler table, tolerates
  2-tuple (`name, handler`) and 3-tuple (`name, handler, annotations`)
  entries, omits the `annotations` kwarg entirely when an entry carries no
  annotation (keeping today's exact `add_tool` call shapes), logs
  `registered tool %s` per tool, and owns the docstring convention once.
- The twenty-two table-carrying modules keep their `_TOOL_HANDLERS` data and
  `TOOL_NAMES` constants; each `register(server)` collapses to a one-line
  delegation to `register_tools(server, _TOOL_HANDLERS)`. The two modules
  that hardcode `annotations=READ_ONLY` in their register loop
  (`package_build_diagnostics`, `package_history`) fold that constant into
  their table entries, so all twenty-two call sites end up identical.
- Out of scope: the seven modules whose `register` calls `add_tool` directly
  without a table (`package_info`, `package_files`, `package_search`,
  `url_fetch`, `portage_environment`, `package_source_extraction`,
  `package_documentation`) — their bodies are already one to three lines,
  and wrapping them in a table would add ceremony rather than remove
  duplication. The manual `TOOL_NAMES` literals in `package_history` and
  `package_build_diagnostics` also stay as they are; tests read them
  module-level and the helper does not derive names.
- Process (per issue #1's resolution requirement): every commit produced for
  this change references the issue in its message (`Refs #1`), and the final
  task closes GitHub issue #1 so it ends as CLOSED.

## Capabilities

### New Capabilities

- None — pure refactor, no spec-level behavior changes; the change opts out
  via `skip_specs: true` in `.openspec.yaml`.

### Modified Capabilities

- None. No existing spec covers the tool-registration mechanism, and every
  client-visible contract (tool names, annotations, descriptions, response
  shapes) is unchanged.

## Impact

- **Code**: one new module (`src/mcp_gentoo/tool_registry.py`); twenty-two
  tool modules lose their `register` loop bodies and gain a one-line
  delegation; no changes to `server.py` (the per-module `register(server)`
  entry points stay — `test_doc_tool_names.py`'s C3 guard matches exactly
  those lines).
- **Tests**: new unit test for the helper itself (fake server, no Portage —
  unit tests stay Gentoo-independent); all existing registration tests must
  pass unmodified, which is the behaviour-preservation proof. The
  integration tier (`make qemu_test`, ADR 0014) must pass unmodified in the
  VM too, since every integration tool call exercises the migrated
  registration path end to end.
- **Docs**: none — no tool is added, renamed, or removed, so the README
  tools section and `tests/prompts/` coverage are unaffected (the
  config.yaml prompt-review rules do not trigger).
- **GitHub**: issue #1 is closed as the final task; commit history links to
  it via `Refs #1` footers.