# Tasks

Commit convention for this change (issue #1): every commit's message
references `#1` (a bare mention creates the cross-reference in the issue
timeline); the issue itself is closed explicitly in task 4.1, not via a
closing keyword. No MCP tool is added, renamed, or removed, so the
`tests/prompts/` review and README tools-section rules do not trigger.

## 1. Shared helper

- [x] 1.1 Create `src/mcp_gentoo/tool_registry.py`: the `ToolEntry` type
  alias (2-tuple `name, handler` | 3-tuple `name, handler, annotations`) and
  `register_tools(server, handlers)` per design.md decisions 1, 3, 4, 7 —
  iterate in order, call `server.add_tool(handler, name=name)`, pass
  `annotations=` only when the entry carries one, log `registered tool %s`
  per tool at debug under the module logger, and own the "no description
  string is passed" convention docstring; `MCPServer` under `TYPE_CHECKING`,
  `ToolAnnotations` from `mcp_types` at runtime. Commit referencing `#1`.
  Verification: `uv run mypy src/mcp_gentoo/tool_registry.py` and
  `uv run ruff check src/mcp_gentoo/tool_registry.py` both exit 0.
- [x] 1.2 Add `tests/unit/test_tool_registry.py` with a recording fake
  server (no Portage/Gentoo imports): 2-tuple entries register without an
  `annotations` kwarg; 3-tuple entries forward their annotation object
  unchanged; registration order matches the table; no `description`/`title`
  kwarg is passed; one debug `registered tool %s` record per tool (caplog).
  Commit referencing `#1`. Verification:
  `uv run pytest tests/unit/test_tool_registry.py` exits 0 with all cases
  passing.

## 2. Migrate the table-carrying modules

- [x] 2.1 Variant A (13 modules: `news`, `toolchains`, `package_keywords`,
  `package_masks`, `package_licenses`, `package_env`,
  `package_dependencies`, `use_flags`, `package_use_flags`, `package_sets`,
  `profiles`, `repositories`, `host_info`): replace each `register()` body
  with `register_tools(server, _TOOL_HANDLERS)`, drop the copied docstring
  paragraph, keep `_TOOL_HANDLERS`/`TOOL_NAMES` untouched, fix imports.
  Commit referencing `#1`. Verification: `uv run pytest tests/unit` exits 0
  with the existing per-module registration tests unmodified;
  `grep -l "server\.add_tool" src/mcp_gentoo/*.py` no longer lists any of
  the 13.
- [x] 2.2 Variant B (7 modules: `file_tools`, `file_search`,
  `session_history`, `config_updates`, `package_install`,
  `package_uninstall`, `package_depclean`): same one-line delegation; their
  tables already carry annotations, so no data changes. Commit referencing
  `#1`. Verification: `uv run pytest tests/unit` exits 0 (the
  `package_uninstall` fake-server test, which requires the `annotations`
  kwarg, passes unmodified); `grep -l "server\.add_tool" src/mcp_gentoo/*.py`
  lists only the 7 variant-D modules plus `tool_registry.py`.
- [x] 2.3 Variant C (2 modules: `package_build_diagnostics`,
  `package_history`): fold `READ_ONLY` into each `_TOOL_HANDLERS` entry as a
  third element (design.md decision 2), widen the table type annotations to
  match, delegate `register()`; leave the manual `TOOL_NAMES` literals and
  `TOOL_NAME_*` constants untouched. Commit referencing `#1`. Verification:
  `uv run pytest tests/unit/test_package_build_diagnostics.py
  tests/unit/test_package_history.py` exits 0 with both registration tests
  unmodified (annotations still forwarded per entry).

## 3. Integration gate

- [x] 3.1 Run the full gate over the migrated tree. Verification:
  `make check` (install, lint, typecheck, test-unit, doctor) exits 0;
  `grep -l "server\.add_tool" src/mcp_gentoo/*.py` output is exactly the 7
  variant-D modules plus `tool_registry.py`.
- [x] 3.2 Run the integration tier in the QEMU VM (ADR 0014):
  `make qemu_test`. No new integration tests — behaviour is preserved, so
  the existing `tests/integration` suite must pass **unmodified**: every
  integration tool call exercises the migrated registration path end to
  end. Verification: `make qemu_test` exits 0 with the full suite passing
  in the VM.

## 4. Issue resolution

- [x] 4.1 Close GitHub issue #1 after the gate is green:
  `gh issue close 1 --repo Sheridan/mcp-gentoo --comment "..."` naming the
  change and the helper module. Verification:
  `gh issue view 1 --repo Sheridan/mcp-gentoo --json state --jq .state`
  prints `CLOSED`.

## Workflow follow-up

- Archive the change once review requirements are satisfied; the lifecycle
  commit-and-push message should also reference `#1` so the pushed history
  stays linked to the issue.
- Verify the archived result (`openspec status`, archived change location).