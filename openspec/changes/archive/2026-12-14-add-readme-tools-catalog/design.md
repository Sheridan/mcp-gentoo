# Design

## Context

See proposal.md — Why. The state that shapes the approach:

- The README `## Tools` section sits between `<!-- tools:start -->` and
  `<!-- tools:end -->` markers; its text already declares the table generated
  from `build_server(...).list_tools()` with each summary being the first
  sentence of the tool's client-facing description, and asks for manual
  regeneration between the markers. There is no generator script.
- The registry is 19 modules, each exposing `TOOL_NAME`/`TOOL_NAMES` and a
  `register(server)`; `server.py` registers them in a fixed order, and
  `tests/unit/test_server.py` keeps the canonical list. 66 tools total.
- Capability docs pages in `docs/` map 1:1 to modules, and `mkdocs.yml` nav
  lists them — except `file_tools` (11 tools), `file_search` (2), and
  `portage_environment` (1), which have no page and no nav entry.
- `openspec/config.yaml` → `rules.tasks` already carries the prompt-coverage
  rule ("a change that adds, renames, or removes an MCP tool SHALL include a
  task to review and update tests/prompts/ …; verification: …") — the
  established pattern for a tool-change obligation.
- `AGENTS.md` is pointers-not-rules: it points at where each convention
  lives and never restates rules.

Exploration decisions (from the user): hybrid grouping (domains + module
tables), rule-only enforcement (no test gate), create the two missing docs
pages in this change, and an under-development status block in the README
whose removal condition is the arrival of direct package-management tools.

## Goals / Non-Goals

**Goals:**

- A deterministic, regenerable README tools catalog: domain → module table →
  docs page, with every registered tool present exactly once.
- The rule that keeps the catalog current, and the pointer that makes the
  rule visible to agents at session start.
- Full docs coverage: every tool in the catalog links to a capability page.

**Non-Goals:**

- No `src/` changes: no category metadata in tool modules, no generator
  script, no Makefile target.
- No README-consistency unit test (design recorded in `todo-tmp.md` if ever
  wanted).
- No `tests/prompts/` changes: tool names and descriptions do not change, so
  the existing prompt-coverage rule is not triggered.
- No refresh of the stale status paragraph / `Pages` list in `docs/index.md`.

## Decisions

### 1. Eight domains; modules keep the mechanical mapping

Each registry module belongs to exactly one domain; each module table links
to that module's capability page. Domain names are English (docs convention).

| Domain (`###`) | Modules (tools) | Docs page(s) |
|---|---|---|
| Packages | package_info (1), package_dependencies (5), package_search (1), package_files (1) | package-inspection, package-dependencies, package-search, package-files |
| USE flags | use_flags (4), package_use_flags (3) | use-flags, package-use-flags |
| Host configuration | package_sets (6), package_keywords (3), package_masks (3), portage_environment (1) | package-sets, package-keywords, package-masking, **portage-environment (new)** |
| Repositories | repositories (8) | repositories |
| Filesystem | file_tools (11), file_search (2) | **filesystem-tools (new)** |
| Host | host_info (5), toolchains (2) | host-information, toolchains |
| News | news (6) | news |
| Fetch & package sources | url_fetch (1), package_source_extraction (1), package_documentation (2) | url-fetch, package-source-extraction, package-documentation |

8+7+13+8+13+7+6+4 = 66 — every tool lands in exactly one domain.

Rationale: per-module tables alone would give 19 thin tables (six with a
single row); editorial domains alone would make the tool→page mapping manual
and drifting. The hybrid keeps the mapping mechanical (module = spec = page)
while the domains carry the readability. Alternative considered: flat single
table (the status quo) — rejected, it is what this change replaces.

The mapping lives **only** in the marker instructions inside the README
(domain → modules → page). Putting category metadata into the tool modules
was rejected: it would touch `src/` for a purely presentational grouping and
create a second source of truth next to the registration order.

### 2. One docs link per module table, not per row

All tools of a module share one capability page, so 66 per-row links would be
noise. Each module block is: bold module label + link line, then the table.
Links are repo-relative (`docs/<page>.md`) so they work on GitHub and in the
mkdocs site alike.

### 3. Regeneration stays manual; the marker instructions carry the recipe

The marker text is rewritten to: derive rows from `build_server(...).list_tools()`
(summary = first sentence of the description, carried over verbatim from the
current table where the tool is unchanged), place each module under its
domain per the mapping table, keep the docs links. New modules go to the
nearest domain or open a new one — the decision is recorded in the same edit.
Alternative considered: a generator script under `tools/` with a Makefile
target — rejected: the Makefile holds no build logic, and a script is a
maintenance point for a table that the same change which adds the tool can
regenerate deterministically from the recipe.

### 4. The status block is outside the markers and states its own expiry

The block replaces the current `**Status:**` line near the top of the README
(two status lines would drift), sits outside `tools:start/end` so
regeneration never touches it, and says plainly: the project is under
development; direct package management — install, remove, update — is not
implemented; the note is removed when those tools land. Self-documenting
expiry beats a second rule entry: the condition travels with the text.
English, per the docs convention — the Russian wording in the task was the
block's meaning, not its literal text.

### 5. Rule wording mirrors the prompt-coverage rule

One entry in `openspec/config.yaml` → `rules.tasks`, in the established
SHALL + verification shape:

> "A change that adds, renames, or removes an MCP tool SHALL include a task
> to regenerate the README tools section between the `tools:start`/`tools:end`
> markers (domain grouping, module tables, docs links, first-sentence
> summaries); verification: manual review that the section equals
> `build_server(...).list_tools()` and every module links to its docs page."

And one pointer row in `AGENTS.md`'s table:

> `| Tools catalog | README.md ## Tools (between the tools markers) + the per-capability docs pages; the update rule lives in openspec/config.yaml rules.tasks |`

`AGENTS.md` stays pointers-not-rules: it points at the catalog and at where
the rule lives, without restating it.

### 6. The two new docs pages follow the existing page pattern

Pattern (per `docs/package-inspection.md`): intro paragraph, "Calling it"
argument tables, response shape, boundaries with ADR/spec references.

- `docs/filesystem-tools.md` — the 11 `file_tools` tools and the 2
  `file_search` tools; content sourced from the module docstrings and the
  `filesystem-tools` / `filesystem-protection` specs; boundaries cite the
  path protection and ADR 0013 (unit sandbox removal), and the background
  job model of `search_files`/`search_status` (same pattern as repo sync).
- `docs/portage-environment.md` — `get_portage_environment`; content sourced
  from the module docstring and the `portage-environment` spec.
- Nav placement in `mkdocs.yml`: "Filesystem tools" after "Package files";
  "Portage environment" after "USE flag configuration".

## Risks / Trade-offs

- [Rule-only enforcement is bypassable — a change can add a tool and skip
  the README task] → Accepted deliberately (user decision; the
  `todo-tmp.md` analysis calls this a discipline request, not a gate).
  Mitigations: the marker recipe makes regeneration mechanical, the AGENTS.md
  pointer surfaces the obligation at session start, and the rule's
  verification step names the exact check.
- [Domain mapping is manual — a new module needs a domain decision] → The
  marker instructions state the rule (nearest domain, or open a new one and
  record it); the new config rule's task forces the mapping to be revisited
  in the same change that adds the module.
- [Manual regeneration can drift or half-update the table] → Same mitigation
  as above; the recipe pins summaries to the registry's own descriptions, so
  drift is visible on review.
- [Two docs pages duplicate generated api-reference content] → Existing
  capability pages already duplicate it the same way; the pages carry the
  contracts, api-reference carries the signatures.

## Migration Plan

Docs-only change; no deployment, no data. Rollback is `git revert`.

## Open Questions

None that change the approach or task breakdown. (Whether to ever add the
test gate, and whether to refresh `docs/index.md`, are deferred by decision —
both recorded as non-goals.)