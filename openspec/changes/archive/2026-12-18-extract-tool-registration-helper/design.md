# Design

## Context

See proposal.md — Why. The current state, verified against the tree (not
assumed):

- 29 modules define `register(server: MCPServer[None])`, called one per line
  from `server.py::build_server` (lines 182–210).
- 22 of them carry a `_TOOL_HANDLERS` table plus the registration loop and
  the copied "No description string is passed…" docstring paragraph. They
  split into three variants:
  - **A — 2-tuple table, no annotations** (13 modules): `news`,
    `toolchains`, `package_keywords`, `package_masks`, `package_licenses`,
    `package_env`, `package_dependencies`, `use_flags`, `package_use_flags`,
    `package_sets`, `profiles`, `repositories`, `host_info`. Loop calls
    `server.add_tool(handler, name=name)`.
  - **B — 3-tuple table with `ToolAnnotations`** (7 modules): `file_tools`,
    `file_search`, `session_history`, `config_updates`, `package_install`,
    `package_uninstall`, `package_depclean`. Loop calls
    `server.add_tool(handler, name=name, annotations=tool_annotations)`.
  - **C — 2-tuple table, annotation hardcoded in the loop** (2 modules):
    `package_build_diagnostics`, `package_history`. Loop passes a uniform
    `annotations=READ_ONLY` that lives outside the table.
- The remaining 7 modules call `server.add_tool` directly with no table
  (`package_info`, `package_files`, `package_search`, `url_fetch`,
  `portage_environment`, `package_source_extraction`, `package_documentation`).
- The MCP SDK's real signature is
  `add_tool(fn, name=None, title=None, description=None, annotations: ToolAnnotations | None = None, ...)`
  (verified via `inspect.signature` on the installed SDK).
- Test fake servers diverge: 7 of 9 define `add_tool(self, handler, name)`
  with **no** annotations parameter; `test_package_uninstall`'s fake requires
  `annotations` as a keyword; `test_package_build_diagnostics`'s fake has
  `annotations: Any = None`.
- `test_doc_tool_names.py` carries a C3 guard with the regex
  `^    (\w+)\.register\(server\)$` over `server.py` — the per-module
  `register(server)` entry points and `server.py`'s call lines must survive.
- `TOOL_NAMES` (and single-tool `TOOL_NAME`) are read module-level by
  `test_server.py`, `test_prompt_coverage.py`, `test_doc_tool_names.py`, and
  per-module tests; `package_history` and `package_build_diagnostics` define
  manual literals built from `TOOL_NAME_*` constants used elsewhere.

## Goals / Non-Goals

**Goals:**

- One owner for the registration loop, the debug log line, and the
  docstring convention.
- Behaviour preservation provable by the existing unit and integration
  suites passing unmodified — the host unit suite and the QEMU integration
  tier (`make qemu_test`, ADR 0014): same tool names, same handlers, same
  annotations, same registration order, same `add_tool` call shapes per
  module.
- Unit tests for the new helper that stay independent of Gentoo and Portage
  (fake server only).

**Non-Goals:**

- Converting the 7 direct-call modules (variant D) to the table pattern —
  see decision 6.
- Deriving `TOOL_NAMES` from the tables inside the helper — see decision 5.
- Any change to `server.py`, tool names, annotations, or docs; no MCP tool is
  added, renamed, or removed, so the `tests/prompts/` review and README
  tools-section rules in `openspec/config.yaml` do not trigger.
- An ADR: this is internal code organisation, not a load-bearing
  environment/architecture decision of the kind `docs/adr/` records (compare
  the Portage facade or stderr-logging ADRs). The decisions below are the
  record.

## Decisions

1. **A new `src/mcp_gentoo/tool_registry.py` exposing
   `register_tools(server, handlers)`; every table module keeps a
   `register(server)` that delegates in one line.**
   `server.py` must keep calling `module.register(server)` — the C3 guard in
   `test_doc_tool_names.py` matches exactly those lines, and the per-module
   entry point keeps wiring knowledge in the module. Alternative considered:
   `server.py` iterating a central table — rejected; it would break the C3
   guard and move registration data away from its module.

2. **The helper tolerates 2-tuple and 3-tuple entries; variant C folds
   `READ_ONLY` into its table entries instead of gaining a
   `default_annotations` parameter.**
   After folding, all 22 call sites are the identical
   `register_tools(server, _TOOL_HANDLERS)`, and every registration fact
   (name, handler, annotation) lives in the table. Alternative considered: a
   `default_annotations` kwarg for variant C — rejected; it is a
   special-case parameter used by 2 of 22 modules and splits registration
   facts between table and call site. Alternative considered: normalising
   all 22 tables to 3-tuples with explicit `None` — rejected; it touches
   every table for no behavioural gain.

3. **The helper passes the `annotations` kwarg only when an entry carries
   one; otherwise it calls `server.add_tool(handler, name=name)` exactly as
   variant A does today.**
   For the real SDK the two forms are equivalent (`annotations` defaults to
   `None`, verified via `inspect.signature`). The binding constraint is the
   test suite: 7 of 9 fake servers define `add_tool(self, handler, name)`
   without an annotations parameter, so unconditionally passing
   `annotations=None` would `TypeError` them. Existing tests must pass
   unmodified — that is the behaviour-preservation proof — so the call shape
   per module stays byte-identical. Alternative considered: always pass
   `annotations=None` and update the 7 fakes — rejected; it churns the
   safety net instead of using it.

4. **mypy-strict typing: a `ToolEntry` union alias and length-based
   narrowing.**
   `ToolEntry: TypeAlias = tuple[str, Callable[..., Any]] | tuple[str,
   Callable[..., Any], ToolAnnotations]`, parameter typed
   `Sequence[ToolEntry]`. Verified with a `mypy --strict` probe that all
   three real table shapes — `tuple[tuple[str, Callable[..., dict[str,
   Any]]], ...]` (variant A), `tuple[tuple[str, Callable[..., Any],
   ToolAnnotations], ...]` (variant B), and `tuple[tuple[str, Any,
   ToolAnnotations], ...]` (`package_uninstall`/`package_depclean`/
   `package_install`) — are accepted as `Sequence[ToolEntry]`, and that
   `if len(entry) == 3: entry[2]` narrows without casts. Module tables keep
   their existing type annotations (no churn). `ToolAnnotations` imports
   from the SDK's top-level `mcp_types` package at runtime (the `ToolEntry`
   alias is evaluated at module execution); `MCPServer` stays a
   `TYPE_CHECKING` import, matching every existing tool module.

5. **`TOOL_NAMES`/`TOOL_NAME` stay per-module and unchanged; the helper does
   not derive names.**
   Tests read the constants module-level, and the two manual literals in
   `package_history`/`package_build_diagnostics` are built from `TOOL_NAME_*`
   constants used outside registration. The derived one-liners in the other
   modules are already minimal. Alternative considered: a `tool_names()`
   helper — rejected; it would not remove the manual literals anyway.

6. **Scope: the 22 table-carrying modules convert; the 7 direct-call modules
   stay as they are.**
   Issue #1's example list mentions some of them, but its described pattern
   (`_TOOL_HANDLERS` + loop + docstring boilerplate) does not exist there —
   their `register` bodies are one to three lines of direct `add_tool`.
   Wrapping single tools in a table would add ceremony rather than remove
   duplication. Adopting the pattern there later is a safe follow-up that
   does not affect this change's design or tasks.

7. **The helper owns the per-tool debug log line (`registered tool %s`)
   under its own `mcp_gentoo.tool_registry` logger.**
   Trade-off: those debug records change source module (e.g.
   `mcp_gentoo.news` → `mcp_gentoo.tool_registry`). No test or doc asserts
   the record source (verified by grep), the level and text are unchanged,
   and ADR 0018 governs the handler and level taxonomy, not logger naming.
   Alternative considered: a `logger` parameter — rejected; no consumer
   would pass anything but the default.

## Risks / Trade-offs

- [Debug log records for registration change source module] → Accepted:
  debug-level only, no assertions depend on the source, text and level are
  identical. Recorded here so a future log-reader is not surprised.
- [A future SDK `add_tool` kwarg lands in one place instead of 22] → That is
  the intended benefit; the helper is the single update point.
- [mypy strict rejects a real table shape the probe missed] → Low: the probe
  covered all three shapes present in the tree; the fallback is widening the
  handler component of `ToolEntry`, which stays local to `tool_registry.py`.
- [Variant C folding changes a table's type annotation] → Their `TOOL_NAMES`
  literals and tests assert names only; annotations are still forwarded per
  entry, so `test_package_build_diagnostics`' registration test passes
  unmodified.
- [Helper drifts from the modules' real needs mid-migration] → Migrate in
  variant batches (tasks) with the full unit suite green after each; the
  existing per-module registration tests are the gate.

## Migration Plan

No runtime migration, no deploy step, no data change. Commit order during
implementation (each commit message references issue #1 so the history is
linked to it):

1. `tool_registry.py` + its unit test (suite green).
2. Variant A modules, then B, then C (suite green after each batch).
3. Full `make check` gate.
4. `make qemu_test` — the integration suite runs unmodified in the VM
   (ADR 0014); an unmodified pass is the end-to-end behaviour-preservation
   proof for a change that touches all 22 registration paths.

The final task closes GitHub issue #1 explicitly (`gh issue close`), rather
than relying on a closing keyword in a pushed commit, so the issue state is
deterministic regardless of branch/push timing. Rollback at any point is a
plain `git revert` — nothing persisted changes.