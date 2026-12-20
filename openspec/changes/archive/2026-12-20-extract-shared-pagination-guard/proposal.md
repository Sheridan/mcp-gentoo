# Proposal

## Why

Twenty call sites in fifteen handler modules restate the same
five-line pagination preamble (issue #13): resolve an omitted `limit`
from the configured default, run `require_page` over the resolved
pair, and return the bare `{"status", "reason"}` refusal. The
read-window domain already went through this extraction
(`extract-shared-read-window-shape` added `text_modes.resolve_read_window`);
pagination is the remaining duplicated preamble. Every future change
to the refusal shape or the default-limit resolution would have to be
applied twenty times — the drift the read-window extraction just
removed from the other domain.

## What Changes

- Add `resolve_page(offset, limit)` to `query_args.py` (the pagination
  domain's home, next to `resolve_default_limit` and `require_page`):
  resolves an omitted `limit`, runs `require_page` over the resolved
  pair, and returns `(resolved_limit, refusal | None)`. It follows
  the merged `resolve_read_window` precedent — tuple form, the caller
  shapes the payload (the `query_args` return-not-raise convention) —
  rather than the ready-to-return payload the issue sketched; a
  non-`None` `limit` passes through unresolved, which covers the
  check-only internal site in `package_search._search_set_scope`.
- Re-plumb all twenty `require_page` sites across the fifteen modules
  onto the guard. Behavior is byte-identical: the same refusal
  strings (still produced by `require_page`), the same refusal
  precedence, the same effective-`limit` echo, and
  `package_files`' full-shape `_page_refusal` (which consumes the
  refusal tuple) stay exactly as today. Where an earlier validation
  must refuse first, or an earlier refusal echoes the raw `limit`, the
  guard is placed at the current check position or its refusal return
  is deferred — precedence is preserved (design decisions 2–3).
- Out of scope: the portage-layer defensive default resolution in
  `portage_news.py` and `portage_sets.py` — internal-call safety nets,
  not handler preambles.

Pure refactor: no spec-level behavior change, `skip_specs: true`. The
`query-conventions` requirements already describe this behavior
("Pagination arguments outside their domain refuse with invalid_page";
a call without `limit` carries the server-configured default) and no
requirement text changes. No MCP tool is added, renamed, or removed,
and no tool's arguments or response contract change, so the prompts
and README review tasks of the project rules do not apply.

## Capabilities

### New Capabilities

None — pure refactor. The change sets `skip_specs: true` in its
`.openspec.yaml`; specs describe behavior, and no requirement text
changes.

### Modified Capabilities

None.

## Impact

- **Code**: `src/mcp_gentoo/query_args.py` (one new helper; uses only
  same-module functions — no new imports, no cycle), and the fifteen
  handler modules: `config_updates.py`, `file_search.py`,
  `file_tools.py`, `news.py`, `package_depclean.py`,
  `package_documentation.py`, `package_files.py`, `package_history.py`,
  `package_search.py`, `package_sets.py`, `package_uninstall.py`,
  `profiles.py`, `repositories.py`, `session_history.py`,
  `use_flags.py`.
- **Conventions**: logging — untouched. Portage access — untouched (the
  guard is pure Python over already-parsed arguments; no Portage call
  moves or is added). Packaging, deployment, secrets — untouched. No
  new config keys: the default page size stays `[query].default_limit`
  (ADR 0033).
- **Tests**: `tests/unit/test_query_args.py` gains guard tests
  (omitted-limit resolution, in-domain pass-through, out-of-domain
  refusal, already-resolved pass-through) — pure Python, host-runnable
  per the design rule. The existing per-module `invalid_page` tests
  (present for every affected module) are the regression gate: their
  assertions must pass unchanged.
- **Environment**: verified against this tree (HEAD `771cff1`), not
  assumed — `grep` counts 20 `require_page` call sites in the 15
  modules and 22 `resolve_default_limit` call sites (20 handler-level,
  2 portage-layer, out of scope); `make check` runs host-side (lint +
  typecheck + unit + doctor); the QEMU golden image is present
  (`.qemu/golden.qcow2`) for an optional integration pass, since
  fifteen runtime modules change even though behavior does not.