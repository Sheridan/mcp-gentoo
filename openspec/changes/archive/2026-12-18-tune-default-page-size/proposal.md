# Proposal

## Why

Audit item S1-5 (2026-12-11, confirmed) found the default page size of 512
consistent between the query-conventions spec and the code — every paginating
module carries `DEFAULT_LIMIT = 512` — yet divergent from the server's
LLM-facing purpose. Measured on the audit host: `list_package_files` for ghc
yields a ~120 KB first page (~30K tokens, ~234 B per entry) at the default;
`inspect_package` for clang returns ~33 KB carrying every version.

The primary consumer is an LLM with a context window. For that caller the
token cost of the first page outweighs the cost of extra round-trips:
`total` is always reported, so a smaller default hides nothing — the
「nothing hidden」 and 「no implicit filtering」 conventions stay intact,
since a caller that wants a bigger page asks for it explicitly. The value
512 carries no recorded rationale — no ADR, no design note; it appeared
with the pagination convention itself (use-flags era, `a375558`) — so
lowering it contradicts no documented decision.

## What Changes

- **Default page size 512 → 64** for every paginating tool: the
  query-conventions requirement text, the three per-tool spec restatements
  (`package-files`, `package-history`, `package-removal`, including their
  pagination scenarios), the pagination table in `docs/query-conventions.md`,
  the `DEFAULT_LIMIT` constants (14 modules, plus `DEFAULT_MAP_LIMIT` in
  `package_documentation.py`), and the handler docstrings that state
  「default 512」 — those docstrings are the tool descriptions.
- This is spec-level behavior (the default is codified in query-conventions),
  not pure tooling: no `skip_specs`.
- Client-visible behavior change for anyone relying on the default page
  size: the first page carries at most 64 entries instead of 512. Explicit
  `limit` values are unaffected; the pagination domain (`limit` ≥ 1,
  `offset` ≥ 0, no hard maximum) and the `invalid_page` refusal are
  unchanged.
- `inspect_package` is out of scope for this change, by decision — not
  because its measurement is an extreme case, but to keep this change's
  radius to the pagination default. The gap is real: the spec-mandated
  cross-version report (「without a version → every version」,
  package-inspection) runs ~33 KB for popular packages like clang, which
  are exactly what callers inspect. The agreed fix shape — an explicit
  `fields` projection (default full, unknown name refused, `cpv` always
  carried) — and the rejection of version pagination as the wrong lever
  are recorded in design.md decision 4 for the follow-up change.
- Alternatives considered and rejected (guidance-only, byte-budget
  pagination): recorded in design.md.

## Capabilities

### New Capabilities

(none)

### Modified Capabilities

- `query-conventions`: the pagination requirement's default limit changes
  from 512 to 64.
- `package-files`: the file-list pagination requirement and its
  「more files than one page」 scenario adopt the 64-entry default.
- `package-history`: the history pagination requirement's default becomes
  64.
- `package-removal`: the check-result pagination requirement and its
  「a large set paginates」 scenario adopt the 64-entry default.

## Impact

- **Code**: `DEFAULT_LIMIT = 512` in 14 modules (tool modules and their
  portage adapters; `news.py` and `package_sets.py` import the constant
  from the adapter), `DEFAULT_MAP_LIMIT = 512` in `package_documentation.py`,
  and ~15 docstrings stating 「default 512」. Docstrings are the
  client-facing descriptions, so the README tools section between the
  `tools:start`/`tools:end` markers gets regenerated.
- **Tests**: default-value assertions — `test_package_search.py:154`,
  `test_use_flags.py:236`, `test_server.py:356` (JSON-schema default),
  `test_package_files.py` (the 1200-file default-page case),
  `test_package_documentation.py:514`; and
  `tests/prompts/groups/package-search.md:79`, which names the default.
- **Docs**: `docs/query-conventions.md` pagination table.
- **Conventions touched**: query conventions (pagination domain) only —
  logging, Portage access, packaging, deployment, and secrets are
  unaffected. No ADR: the value has no recorded rationale to contradict,
  and the decision lives in this change's design.md.
- The ghc/clang measurements are the audit's 2026-12-11 host runs, cited
  rather than re-derived; the change itself needs nothing beyond
  `make check`.