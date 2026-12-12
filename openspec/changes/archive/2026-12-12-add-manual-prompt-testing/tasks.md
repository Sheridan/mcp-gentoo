# Tasks

## 1. Operator guide and prompt format

- [x] 1.1 Create `tests/prompts/README.md` — the operator guide: the three tiers and what each demonstrates, the read-only definition (no tool changes machine state; filesystem operations under `/tmp` allowed; no server-side read-only mode exists), the `/tmp` sandbox convention (`/tmp/mcp-gentoo-manual-<run-id>/`), the cleanup policy and disposable-target requirement for write tiers, the note that target choice is the operator's (no execution infrastructure ships with the prompts), and the `Covers:` block format (design decisions 2, 3, 5). Verify: the file exists and `grep -c` for the section anchors `Tier`, `Read-only`, `Sandbox`, `Cleanup`, `Covers` each returns ≥ 1.
- [x] 1.2 Write `global.md` — the tour tier: natural-task scenarios touching every module at least once, error-handling observation points, and a `Covers:` block listing all 45 registered tool names (design decisions 2, 4-C4). Verify: `grep -c '^- \`' tests/prompts/global.md` returns 45, the file contains at least one fenced prompt block per scenario, and a `uv run python` one-liner diffing the Covers names against the union of the modules' `TOOL_NAMES` reports an empty diff in both directions.

## 2. Read-only tier

- [x] 2.1 Write `read-only.md` — scenarios for all 30 non-mutating tools, the 7 filesystem mutators confined to the `/tmp` sandbox (create → edit → copy/rename → chmod/chown → delete inside the sandbox), and the safe protection probes (`delete_path /etc/passwd` and a create directly under `/`, both expected to return `protected_path` naming the rule; unprotected paths are never probed), plus a `Covers:` block listing exactly the 30 read-only names (design decisions 4-C5, 5). Verify: `grep -c '^- \`' tests/prompts/read-only.md` returns 30, the file names no write tool (grep for the 15 write names returns 0 matches), and the sandbox and probe scenarios are present as fenced prompt blocks.

## 3. Group files

- [x] 3.1 Write the four single-tool group files — `groups/package-inspection.md`, `groups/package-search.md`, `groups/package-files.md`, `groups/portage-environment.md`: scenarios with natural tasks and edge cases (unknown atom, no matches, empty set), each with a `Covers:` block holding its module's name. Verify: each file exists; `grep -c '^- \`'` returns 1 for each; each contains a fenced prompt block and a "what to observe" checklist.
- [x] 3.2 Write `groups/package-dependencies.md` (5 tools) and `groups/use-flags.md` (4 tools): per-tool scenarios plus error paths (unknown atom, flag not present), each file's `Covers:` block holding its module's names. Verify: `grep -c '^- \`'` returns 5 and 4 respectively; every tool name appears in a scenario's observation checklist.
- [x] 3.3 Write `groups/host-information.md` (5 tools): scenarios per tool (OS identity, hardware inventory, storage, SMART, network) noting that results depend on the target host — the checklist verifies shape and `status`, not specific devices. Verify: `grep -c '^- \`'` returns 5; each tool has its own fenced prompt block.
- [x] 3.4 Write `groups/package-sets.md` (6 tools) and `groups/repositories.md` (8 tools): read scenarios first, then write scenarios carrying the disposable-target requirement and the confirm-the-plan step (the model lists intended mutations before performing them); `Covers:` blocks hold 6 and 8 names. Verify: `grep -c '^- \`'` returns 6 and 8; both files state the disposable-target requirement; every write scenario includes the confirm-the-plan instruction.
- [x] 3.5 Write `groups/filesystem-tools.md` (11 tools) and `groups/file-search.md` (2 tools): read scenarios anywhere, write scenarios confined to the `/tmp` sandbox with cleanup, protection-rule observation points (`protected_path` for `/etc/passwd` and `/`), search scenarios for both background-search tools; `Covers:` blocks hold 11 and 2 names. Verify: `grep -c '^- \`'` returns 11 and 2; the filesystem write scenarios all reference the sandbox convention from `README.md`.

## 4. Coverage test

- [x] 4.1 Write `tests/unit/test_prompt_coverage.py` implementing the contract from design decision 4: the registry imported from the modules' `TOOL_NAME`/`TOOL_NAMES` (same pattern as `test_server.py`), the explicit module→group-file dict, the hardcoded 15-name write tuple with a comment pointing at the authoritative sources, and checks C1 (no stale names), C2 (no gaps), C3 (per-module coverage), C4 (global equals registry), C5 (read-only equals registry minus writes). The test imports nothing from Portage and reads only the `Covers:` blocks. Verify: `uv run pytest tests/unit/test_prompt_coverage.py -q` passes; then the mutation probe — temporarily delete one `- \`inspect_package\`` line from `groups/package-inspection.md`, rerun, expect a C3 failure naming the tool, restore the line, expect pass.

## 5. Planning rule and README mention

- [x] 5.1 Append two rules to `rules.tasks` in `openspec/config.yaml`: a change that adds, renames, or removes an MCP tool SHALL include a task to review and update `tests/prompts/` (verification: `tests/unit/test_prompt_coverage.py`); a change that alters a tool's arguments or response contract SHOULD include the same review task (design decision 6). Verify: `openspec instructions tasks --change "add-manual-prompt-testing" --json` still returns successfully with the new rule listed under `rules` (proves the YAML parses and the CLI reads it).
- [x] 5.2 Add a section to the root `README.md` mentioning the manual prompt-run tier — what it is (operator pastes prompts from `tests/prompts/` into an LLM chat connected to a running server), the three tiers, and a link to `tests/prompts/README.md`; place it next to the existing testing discussion in the Development section. Verify: `grep -n 'tests/prompts' README.md` returns at least one link.

## 6. Integration check

- [x] 6.1 Run the full host suite: `make check` passes — lint and format on the new test file, mypy strict on it, the unit suite including `test_prompt_coverage.py`, and `doctor`. Verify: `make check` exits 0.

## Workflow follow-up

- Archive the change after review is satisfied; the lifecycle action `commit-and-push` commits and pushes the archived result.