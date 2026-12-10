# Tasks

## 1. Scan core: membership filter (portage_read)

- [x] 1.1 Add an optional membership filter to the `_search_tree` core: a
  `(repository, package)` pair whose package is not in the filter is skipped
  at phase-1 enumeration, so `cp_list` and the description reads never run
  for it, and the scan entry reports the full set of tree CPs it enumerated
  (for absent-member computation). Verify: new unit tests in
  `tests/unit/test_portage_read.py` with fake callbacks pin both — a
  non-member pair triggers no description read, and the enumerated tree CPs
  are visible to the caller; `make test-unit` passes.

## 2. Set facade (portage_sets)

- [x] 2.1 Add the typed read entry that resolves a set's members to
  `(atom as written, bare category/package)` pairs through
  `SetConfig.getSetAtoms` and the `Atom` object's components (no string
  parsing), returning `None` when no set of that name exists. Verify: unit
  tests in `tests/unit/test_portage_sets.py` with fake registry rows cover
  an operator-form member (`>=cat/pkg-1.2`) normalizing to its bare CP and
  the missing-set case; `make test-unit` passes.
- [x] 2.2 Add the composed read entry `search_packages_in_set` running
  resolution plus the membership-filtered tree scan inside one blocking
  call, and the pure absent-member selection: absent = member CPs minus
  enumerated tree CPs, narrowed to pattern-matching members when a pattern
  is present and to every absent member when it is omitted. Verify: unit
  tests with fake scan pieces pin the selection rules and the typed result
  (matches + absent); `make test-unit` passes.

## 3. Tool layer (package_search)

- [x] 3.1 Implement the scope dispatch and the set-scope response
  shaping: `@`-prefixed scope resolves through the set facade; an
  unresolvable set returns `set_not_found` (reason naming the set and
  pointing at `list_sets`) in the scope phase, before pattern compilation;
  set-scope responses carry `packages` (tree-style `{repository, package}`
  entries), `not_in_tree` (`{"atom", "reason"}` entries), the echoed
  `scope`, and pagination; the `invalid_scope` reason for non-`@` values
  states that `@`-prefixed values are set references and names `list_sets`.
  Verify: unit tests in `tests/unit/test_package_search.py` pin each status
  and shape key, the precedence of `set_not_found` over `invalid_pattern`,
  that a bare set name (`world`) is `invalid_scope`, and that the three
  plain scopes' responses are unchanged; `make test-unit` passes.
- [x] 3.2 Update the handler docstring — the client-facing tool
  description — with the `@` rule, the `list_sets` discovery cross-reference,
  the set-scope semantics (tree search restricted to resolved members,
  `not_in_tree`), and the `set_not_found` status. Verify: `make doc` builds
  and the rendered `search_packages` description in the built docs contains
  the `@` rule and the `list_sets` reference.

## 4. Integration coverage (tests/integration)

- [x] 4.1 Add end-to-end set-scope tests on an isolated config root
  (`MCP_GENTOO_PORTAGE_CONFIG_ROOT`, the `isolated` fixture pattern from
  `tests/integration/test_package_sets.py`): seed a user set with real
  `package_list` atoms — one written with an operator prefix — plus one
  grammatically valid atom absent from every tree; verify against the
  running server that a member matches by atom and by DESCRIPTION substring,
  a matching non-member package is not reported, the operator atom matches
  by bare CP, the absent atom lands in `not_in_tree` when the pattern
  matches it and not otherwise, an omitted pattern lists every absent
  member, and the response echoes `scope` `"@<name>"`; `make
  test-integration` passes.
- [x] 4.2 Add the error-path end-to-end tests: `scope="@nosuchset"` returns
  `set_not_found` with a reason naming the set and `list_sets`, also when
  the pattern is invalid (scope-phase precedence); an unrecognized
  non-`@` scope returns `invalid_scope` whose reason teaches the `@`
  convention; verify over the running server; `make test-integration`
  passes.

## 5. Docs

- [x] 5.1 Update `docs/package-search.md`: the scope table gains the
  `@set` family, a section describes the set-scope semantics (resolved
  members, operator normalization, `not_in_tree`, pattern-awareness of the
  absent list), the statuses table gains `set_not_found`, and the response
  shape section shows a set-scope example. Verify: `make doc` builds and the
  documented example matches the shape the integration tests in group 4
  exercise.

## 6. Whole-suite gate

- [x] 6.1 Run `make check` end to end; expected outcome: install, lint,
  typecheck, test-unit, test-integration, and doctor all pass.