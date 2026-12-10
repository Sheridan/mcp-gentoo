# Proposal

## Why

`search_packages` can search the tree, the installed database, and orphans,
but not a package set — even though the server already enumerates and
curates sets (`list_sets`, `get_set`). "Which packages matching X are in
`@world`" today needs two calls plus a client-side intersection, and the
client cannot grep version DESCRIPTIONs at all. Adding a set scope completes
the discovery loop: an LLM client lists the sets, picks one, and searches
inside it with the same pattern grammar, pagination, and read-only contract
as every other scope.

## What Changes

- `search_packages` accepts a new family of `scope` values: any string
  starting with `@` is a package-set reference (`@world`, `@security`, user
  sets). The rule is Portage-native (`emerge @world`), so LLM clients guess
  it correctly even before reading the tool description.
- The set scope is a **tree search filtered by the set's resolved members**:
  the candidates are the set's resolved members — references to other sets
  expanded, exactly what `get_set` reports — and a `(repository, package)`
  pair is reported only when its package atom is a member. Pattern matching
  is unchanged (atom or any version's `DESCRIPTION`, per query-conventions).
- Set members absent from every configured tree are reported in a new
  `not_in_tree` response list with a reason — never silently dropped
  (query-conventions: tool output hides nothing). The list applies to the
  set scope only.
- New status `set_not_found` for an `@`-scope that resolves to no set on
  the host — reusing the `package-sets` vocabulary rather than inventing a
  second name — reported in the scope phase, before pattern compilation.
  The `invalid_scope` reason for non-`@` unknown values now teaches the
  `@`-convention and points at `list_sets`.
- The tool docstring (the client-facing description) documents the `@` rule
  and cross-references `list_sets` for discovery; `docs/package-search.md`
  is updated to match.

Unchanged: the `tree`/`installed`/`orphans` scopes, the response shape of
existing scopes, pagination, progress/cancellation behaviour, and the
read-only contract.

## Capabilities

### New Capabilities

(none)

### Modified Capabilities

- `package-search`: a new requirement — the set scope (tree search filtered
  by resolved set members, `not_in_tree` reporting, `set_not_found` status)
  — and the existing `invalid_scope` requirement is amended: an `@`-prefixed
  scope is a set reference, not an invalid value.

## Impact

- `src/mcp_gentoo/package_search.py` — scope dispatch, the new status and
  response shaping, the handler docstring.
- `src/mcp_gentoo/portage_read.py` / `src/mcp_gentoo/portage_sets.py` —
  typed facade for the set's resolved members and a membership-filtered
  tree scan; Portage access stays facade-only (ADR 0003) and the set
  resolution runs inside the scan thread via `scan_runner`.
- Tests: unit tests for the pure parsing/shaping stay Gentoo- and
  Portage-free; real-Portage coverage goes to `tests/integration` using the
  `CONFIG_ROOT_ENV_VAR` isolation seam.
- Docs: `docs/package-search.md`.
- Conventions touched: Portage access (typed facade, ADR 0003). Logging
  (stderr-only, ADR 0002), packaging, deployment, and secrets are untouched.

Environment constraint verified on the target host (2026-12-10), not
assumed: Portage 3.x `SetConfig.getSetAtoms` resolves `world` to 633 members
across the host's 23 sets, and member atoms include operator forms such as
`>=sys-apps/baselayout-2` — membership matching must normalise the operator,
slot, and USE suffixes off the atom. Set names are keyed bare (no `@`) in
the registry, matching how `get_set` takes its name.

This change introduces spec-level behaviour; it is not `skip_specs`.