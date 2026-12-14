# Tasks

## 1. Capability docs pages (the links the README will point at)

- [x] 1.1 Create `docs/filesystem-tools.md` covering the 13 `file_tools` /
  `file_search` tools, following the existing page pattern (intro,
  per-tool "Calling it" tables, response shape, boundaries: path protection
  per the `filesystem-protection` spec and ADR 0013, and the background job
  model of `search_files`/`search_status`); add
  `- Filesystem tools: filesystem-tools.md` to the `mkdocs.yml` nav after
  "Package files". Verification: `make doc` builds without warnings and the
  page names all 13 tools (`stat_path`, `list_directory`, `read_file`,
  `list_mounts`, `create_path`, `edit_file`, `delete_path`, `rename_path`,
  `copy_path`, `chown_path`, `chmod_path`, `search_files`, `search_status`).
- [x] 1.2 Create `docs/portage-environment.md` covering
  `get_portage_environment`, sourced from the `portage_environment.py`
  docstring and the `portage-environment` spec, following the same page
  pattern; add `- Portage environment: portage-environment.md` to the nav
  after "USE flag configuration". Verification: `make doc` builds without
  warnings and the page documents the tool's arguments and reported
  environment fields.

## 2. README

- [x] 2.1 Replace the current `**Status:**` line near the top of the README
  with the under-development block: English, outside the `tools:start/end`
  markers, stating that the project is still under development, that direct
  package management (install, remove, update) is not implemented, and that
  the block is removed once those tools land (design decision 4).
  Verification: the block sits above `## Tools`, is outside the markers, and
  the old `**Status:**` line is gone.
- [x] 2.2 Restructure the `## Tools` section between the markers into the 8
  domain `###` subsections of design decision 1: per module, a bold label, a
  docs-link line (`docs/<page>.md`), and the `Tool | What it does` table with
  the existing row summaries carried over verbatim; rewrite the marker
  instructions with the regeneration recipe — summaries derived from
  `build_server(...).list_tools()`, the domain→modules→pages mapping table,
  and the rule for new modules (nearest domain, or open a new one and record
  it). Verification: a registry comparison
  (`uv run python -c ...` extracting tool names from `list_tools()` and from
  the README section) reports equal sets — 66 tools, each named exactly
  once — and every docs link target in the section exists on disk.

## 3. Standing rule and pointer

- [x] 3.1 Add the tools-catalog entry to `openspec/config.yaml`
  `rules.tasks`, worded per design decision 5 (SHALL regenerate the README
  tools section between the markers; verification: manual review that the
  section equals `build_server(...).list_tools()` and every module links to
  its docs page). Verification:
  `openspec instructions tasks --change "add-readme-tools-catalog" --json`
  still parses and lists the new rule among `rules`.
- [x] 3.2 Add the Tools-catalog pointer row to the `AGENTS.md` table per
  design decision 5, pointing at the README markers, the docs pages, and the
  config rule without restating it. Verification: the row is present and the
  file stays pointers-not-rules (no rule body copied in).

## 4. Integration check

- [x] 4.1 Run `make check` and `make doc`, and re-run the task 2.2
  registry comparison. Verification: both commands exit 0 and the comparison
  again reports equal sets with all link targets existing.