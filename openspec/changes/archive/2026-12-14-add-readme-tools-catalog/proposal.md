# Proposal

## Why

The README's `## Tools` section is one flat table of all 66 registered tools
in registration order: no grouping, and no links from a tool to the docs page
that carries its full contract. A reader — or an LLM client evaluating the
server — cannot navigate from a tool name to its details, and 14 tools
(the 11 `file_tools` entries, the 2 `file_search` entries, and
`get_portage_environment`) have no capability docs page at all. Nothing yet
obliges a tool change to update the README table, so it can drift silently.
Separately, the project should state plainly that it is still under
development: the direct package-management tools (install, remove, update)
do not exist yet.

## What Changes

- **Restructure the README `## Tools` section** (between the existing
  `<!-- tools:start/end -->` markers) into 8 domain subsections (`###`);
  inside each domain, one table per registry module with the existing
  two-column shape (`Tool | What it does`), row summaries carried over from
  the current generated table. Every module table is headed by a link to its
  capability docs page. The marker instructions are updated to describe the
  grouped shape and how to regenerate it.
- **Add an under-development status block** to the README, outside the
  markers: the project is still under development; direct package management
  (install/remove/update) is not implemented yet. The block states the
  condition for its own removal, so future changes know when to drop it. It
  absorbs the current `**Status:**` line.
- **Add the two missing capability docs pages**, following the existing
  page pattern (what the tools do, arguments, response shape, boundaries):
  `docs/filesystem-tools.md` (the 13 `file_tools`/`file_search` tools) and
  `docs/portage-environment.md` (`get_portage_environment`), plus their nav
  entries in `mkdocs.yml`.
- **Add the standing rule** to `openspec/config.yaml` → `rules.tasks`,
  mirroring the existing prompt-coverage rule: a change that adds, renames,
  or removes an MCP tool SHALL include a task to regenerate the README tools
  section (domains, module tables, docs links, row summaries). Per decision,
  enforcement is the rule plus review — no unit-test gate for now.
- **Add a pointer row in `AGENTS.md`** for the tools catalog (README markers,
  docs pages, the config rule), keeping AGENTS.md pointers-not-rules.

No spec-level behavior changes: this is pure docs/tooling, so the change sets
`skip_specs: true`. No tool names, descriptions, or contracts change; no
`src/` or test changes; `tests/prompts/` stays valid (the existing
prompt-coverage rule is unaffected).

Non-goals: a README-consistency unit test (decided against for now; the
design is already recorded in `todo-tmp.md` if it is ever wanted), and
refreshing the stale `Pages` list / status paragraph in `docs/index.md`.

## Capabilities

### New Capabilities

None — pure docs/tooling change (`skip_specs: true` in `.openspec.yaml`).

### Modified Capabilities

None — no requirement changes.

## Impact

- `README.md` — tools section restructured, status block added.
- `docs/filesystem-tools.md`, `docs/portage-environment.md` — new pages;
  `mkdocs.yml` — two nav entries.
- `openspec/config.yaml` — one new `rules.tasks` entry.
- `AGENTS.md` — one pointer row.
- Affected conventions: documentation only (Markdown, English; mkdocs nav).
  Logging, Portage access, packaging, deployment, and secrets conventions are
  untouched. No environment constraints were discovered — nothing here runs
  against the host.