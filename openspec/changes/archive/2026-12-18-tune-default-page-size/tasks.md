# Tasks

## 1. Shared constant, default 64 (code and its tests)

- [x] 1.1 Add `DEFAULT_LIMIT = 64` to `src/mcp_gentoo/query_args.py` with a docstring tying it to the query-conventions pagination requirement (「default limit 64」). Verification: `uv run python -c "from mcp_gentoo.query_args import DEFAULT_LIMIT; assert DEFAULT_LIMIT == 64"` succeeds and mypy strict passes for the module.
- [x] 1.2 Rewire every page-size definition to the shared anchor: delete the 14 local `DEFAULT_LIMIT = 512` definitions (tool modules plus the `portage_news`/`portage_sets` adapters) and `DEFAULT_MAP_LIMIT` in `package_documentation.py`; re-point `news.py` and `package_sets.py` imports from the adapters to `query_args`; signatures keep `limit: int = DEFAULT_LIMIT` so the JSON-schema default follows. Verification: `grep -rn "DEFAULT_LIMIT = \|DEFAULT_MAP_LIMIT" src/mcp_gentoo` shows exactly one definition — `query_args.py`, value 64 — and `uv run mypy` is strict-green.
- [x] 1.3 Update the default-value assertions and the test import chain: `test_package_search.py:154-156` (constant, echoed `limit`, page length → 64; grow the fixture tree past 64 entries), `test_use_flags.py:236-238,355`, `test_server.py:356` (schema default → 64), `test_package_files.py:213-222` (1200-file default-page case → 64 entries; explicit-limit and past-end cases unchanged), `test_package_documentation.py:514-516` (→ 64), and `test_news.py:17-18` (import `DEFAULT_LIMIT` from the shared anchor, not `portage_news`). Verification: `uv run pytest tests/unit` is green and the remaining `512` literals in tests are explicit-limit inputs only — no assertion treats 512 as a default.

## 2. Convention text and tool descriptions (docs)

- [x] 2.1 Update the pagination table in `docs/query-conventions.md`: `limit` default **512** → **64**. Verification: `make doc` builds and the rendered table shows 64.
- [x] 2.2 Update every docstring that spells the default: all 「default 512」 occurrences in `src/mcp_gentoo/` (handler `limit:` args and pagination notes, module-header notes in `file_tools.py` and `use_flags.py`, and the `package_documentation.py` map-page note). Verification: `grep -rn "default 512" src/mcp_gentoo` is empty, and a spot check of `build_server(...).list_tools()` shows `list_package_files` describing 「default 64」.

## 3. Prompts

- [x] 3.1 Review `tests/prompts/` for stale default-page text: `groups/package-search.md:79` states 「The default limit is 512」 → 64; grep all prompt groups for other default-page-size mentions. Verification: `tests/unit/test_prompt_coverage.py` passes and `grep -rn "512" tests/prompts` carries no default-page mention.

## 4. Integration verification

- [x] 4.1 Review the README tools section between the `tools:start`/`tools:end` markers: docstrings (the descriptions) changed, so confirm the section still equals `build_server(...).list_tools()` — first-sentence summaries are expected unchanged — and every module links to its docs page; regenerate any drift. Verification: manual review of the section against `list_tools()` output with every module's docs link intact.
- [x] 4.2 Final gate: `make check` (ruff, mypy strict, unit tests) passes and `make doc` builds cleanly.