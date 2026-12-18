# Proposal

## Why

The `use-flags` spec never mentions pagination, yet two of its tools return
objectively unbounded lists: the flag-list tool returns thousands of flag
names (the union of documented and tree flags), and the package tool scans
the whole tree for every package using a flag. `query-conventions` mandates
`offset`/`limit`/`total` for every unbounded result list, and the spec
already delegates its atom and regular-expression filters to query-conventions
by name — but pagination is never delegated, and the spec's only explicit
"returned in full" declaration (the USE_EXPAND tool, bounded by design) marks
by contrast what the two scanning tools leave silent. An implementer working
from the spec alone gets no signal to paginate, and the flag-list
requirement's own "omitted, it returns the full set" reads as "return
everything at once" — shipping both tools in violation of the cross-cutting
pagination SHALL. The code and docs already conform (`src/mcp_gentoo/use_flags.py`
paginates both lists; `docs/use-flags.md` pins the default), so the spec is
the artifact lagging behind; the gap dates to the original `add-use-flags`
change, whose delta never carried the pagination wording its own proposal
described.

## What Changes

- Add one requirement to the `use-flags` spec (delta: ADDED): the two
  scanning list tools — the flag-list tool and the package tool — paginate
  their result lists with `offset`, `limit`, and `total` per query-conventions,
  each with its deterministic order named: alphabetical by flag name for the
  flag-list tool, alphabetical by package atom (one entry per package) for
  the package tool.
- The default limit (64), the `invalid_page` refusal domain, and the
  per-page-is-a-fresh-scan semantics stay owned by query-conventions and are
  not restated — the spec delegates them, as it already does for the filters.
- This introduces a spec-level behavior change, not pure tooling:
  `skip_specs` is not set. No code, docs, prompt, or test changes — the
  implementation and docs already match the requirement being added.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `use-flags`: gains one pagination requirement covering the flag-list tool
  and the package tool; every existing requirement is unchanged.

## Impact

- Spec text only: `openspec/specs/use-flags/spec.md` gains one requirement
  when the delta syncs at archive. No source, docs, prompt, or test edits.
- Affected conventions: query-conventions (pagination domain) — referenced
  and delegated to, not changed. No logging, Portage-access, packaging,
  deployment, or secrets impact.
- No environment constraints: this is a static spec/code/doc consistency
  fix; nothing touches host behavior, so there was nothing to verify against
  a target host.