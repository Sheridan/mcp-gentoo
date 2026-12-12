# Proposal

## Why

The automated tiers verify handlers against real Portage (unit fakes; `tests/integration` in the QEMU VM), but nothing verifies the server the way an LLM client experiences it: whether the tool descriptions steer a model to the right call, whether `status`/`reason` responses and error messages read clearly in a chat transcript, and whether a realistic Gentoo question can be answered end to end through the MCP surface. A manual prompt-run tier closes that gap: an operator pastes curated prompts into an LLM chat connected to a running server and observes what happens. The repo needs the prompt set itself, plus a mechanism that keeps the prompts in sync with the tool registry as the server grows — today a new tool would silently go untested by any prompt.

## What Changes

- **New `tests/prompts/` directory** — the manual-run prompt set, in English (repo doc convention). Three tiers:
  - `README.md` — the operator guide: what each tier is for, the read-only definition, the cleanup policy for write prompts, and the fact that the target server is the operator's choice (this change adds no execution infrastructure);
  - `global.md` — a tour covering every registered tool, deliberately not detailed, showing how the MCP works as a whole, including error handling;
  - `read-only.md` — the read-only surface: all 30 non-mutating tools, plus the 7 filesystem mutators strictly confined to a `/tmp` sandbox, plus protection probes against guaranteed-refused paths (`/etc/passwd`, `/`) — a refused mutation changes no state, so the run stays read-only by definition;
  - `groups/*.md` — one detailed file per tool module (11 modules), exercising each module's tools through natural user tasks, including edge cases and error paths.
- **Read-only definition (prompt-level)**: no tool may change machine state; filesystem operations under `/tmp` are allowed. There is no server-side read-only mode (`src/mcp_gentoo/auth.py`, `docs/access.md`: binary token access, no scopes, no interlock on destructive operations), so the boundary is prompt discipline plus the operator's checklist.
- **Machine-readable `Covers:` list in every prompt file** — the tool names that prompt exercises.
- **New unit test `tests/unit/test_prompt_coverage.py`** — two-way consistency between the `Covers:` lists and the registered tool registry (`TOOL_NAMES`): every registered tool appears in at least one prompt; no prompt names an unregistered tool (a rename or removal fails the test). Runs on the host under `make test` — no Gentoo or Portage needed.
- **New planning rule in `openspec/config.yaml`** (`rules.tasks`): a change that adds, renames, or removes an MCP tool SHALL include a task to review and update `tests/prompts/` — verification: `tests/unit/test_prompt_coverage.py`.
- **`README.md`**: a section mentioning the manual prompt-run tier, linking to `tests/prompts/`.
- Explicit non-goals: no server-code changes; no execution infrastructure (no helper that keeps a VM or server alive for manual runs — the operator runs the prompts against whatever server they choose); no server-side read-only mode; no Makefile changes (`make test`/`make check` already run the unit suite).

This change is **pure tooling**: prompts, docs, a planning rule, and a consistency test — no spec-level behavior changes, hence `skip_specs: true`. No conventions are touched: logging, Portage access, packaging, deployment, and secrets all stay as they are.

Environment constraints verified during exploration, not assumed:

- The tool inventory is 45 tools across 11 modules, verified against the registration tables in `src/mcp_gentoo/*.py` and the canonical list in `tests/unit/test_server.py::test_build_server_registers_every_tool`.
- No server-side read-only mode exists: `src/mcp_gentoo/auth.py` and `docs/access.md` state binary access — one token, full API, no scopes, no interlock on destructive operations. The read/write split exists only as tool annotations (`read_only_hint`/`destructive_hint` on the filesystem capability) and capability discipline.
- `/tmp` is not in the protection model (`src/mcp_gentoo/path_protection.py`; spec `filesystem-protection`: built-in patterns `/boot`, `/etc/passwd`, `/etc/shadow`, `/etc/group`, `/etc/gshadow`, the root-directory rule, the own-config rule, the pseudo-filesystem rule) — so "mutations only under `/tmp`" is prompt discipline, not server-enforced. Mutations of `/etc/passwd` or `/` are guaranteed refusals, which is what makes them safe read-only probes.
- Unit tests import the tool modules without Gentoo or Portage (`tests/unit/test_server.py` enumerates every `TOOL_NAMES`; `tests/unit/test_portage_boundary.py` keeps the modules free of `portage` imports), so the coverage test runs on the host.
- `opencode.json` already defines an `mcp-gentoo-vm` client endpoint (`http://127.0.0.1:1338/mcp`), but the VM and its socat bridge exist only during a `make qemu_test` cycle — target choice and lifecycle stay with the operator.

## Capabilities

### New Capabilities

None — pure tooling change (`skip_specs: true`).

### Modified Capabilities

None — no requirement changes.

## Impact

- **New**: `tests/prompts/` (operator README, `global.md`, `read-only.md`, 11 group files), `tests/unit/test_prompt_coverage.py`.
- **Modified**: `README.md` (one section linking to `tests/prompts/`), `openspec/config.yaml` (one planning rule under `rules.tasks`).
- **Unchanged**: `src/`, all specs, the Makefile, the QEMU harness, `deployment/`, `opencode.json`.
- No runtime state: prompts and the coverage test are build-time artifacts.