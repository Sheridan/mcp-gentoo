# Spec Delta

## ADDED Requirements

### Requirement: A set scope searches the tree restricted to a package set's members

A `scope` value beginning with `@` is a package-set reference. The tool SHALL
resolve the named set's members — references to other sets expanded — and
search the configured tree restricted to those members: a `(repository,
package)` pair is reported when its package atom is a member of the set and
the pair otherwise matches per this capability's tree-scope requirements.
The response SHALL echo back the requested `scope`.

#### Scenario: The set scope is selected

- **WHEN** the caller passes `scope="@world"`
- **THEN** the search runs against the configured tree restricted to the
  resolved members of `world` and the response echoes `scope` `"@world"`

#### Scenario: A member matches by description

- **GIVEN** a package that is a member of the selected set
- **WHEN** the pattern matches the DESCRIPTION recorded for any version of
  that package's copy in a repository
- **THEN** the pair is reported

#### Scenario: A matching package outside the set is not reported

- **GIVEN** a tree package that matches the pattern but is not a member of
  the selected set
- **WHEN** the set scope runs
- **THEN** that package is not reported

#### Scenario: A set defined by references to other sets

- **GIVEN** a set whose definition references other sets, such as `world`
- **WHEN** the set scope runs
- **THEN** membership is the set's resolved members, not the literal body of
  its definition

#### Scenario: A user set is selectable

- **WHEN** the caller passes the `@`-prefixed name of a user set listed by
  `list_sets`
- **THEN** the search runs restricted to that set's members

#### Scenario: Member atoms with operator or slot forms match by package

- **GIVEN** a set member written with an operator, slot, or USE-dependency
  suffix, such as `>=sys-apps/baselayout-2`
- **WHEN** the set scope runs
- **THEN** membership is determined by the member's bare `category/package`
  atom

#### Scenario: An omitted pattern lists the set's members present in the tree

- **WHEN** the caller omits `pattern` with a set scope
- **THEN** the result lists every `(repository, package)` pair whose package
  is a member of the set, paginated, without matching

### Requirement: Set members absent from every configured tree are reported explicitly

A set member present in no configured tree SHALL be reported in the
response's `not_in_tree` list with the member atom and a reason, and SHALL
NOT be silently dropped. When a pattern is present, only absent members
whose atom matches the pattern are listed; when the pattern is omitted,
every absent member is listed.

#### Scenario: An orphan member matching the pattern is reported

- **GIVEN** a set containing an atom absent from every configured tree whose
  atom matches the pattern
- **WHEN** the set scope runs with that pattern
- **THEN** `not_in_tree` lists that member with a reason

#### Scenario: An orphan member not matching the pattern is not listed

- **GIVEN** a set containing an atom absent from every configured tree whose
  atom does not match the pattern
- **WHEN** the set scope runs with that pattern
- **THEN** `not_in_tree` does not list that member

#### Scenario: An omitted pattern lists every absent member

- **WHEN** the caller omits `pattern` with a set scope and the set contains
  atoms absent from every configured tree
- **THEN** `not_in_tree` lists every absent member

#### Scenario: Every member is present in the tree

- **GIVEN** every member of the selected set is present in a configured tree
- **WHEN** the set scope runs
- **THEN** `not_in_tree` is empty

### Requirement: A set scope that resolves to no set reports set_not_found

A `scope` value beginning with `@` that names no set on the host SHALL be
reported as `set_not_found` with a reason naming the set and pointing at
`list_sets`; the tool SHALL perform no search.

#### Scenario: An unknown set is reported

- **WHEN** the caller passes `scope="@nosuchset"` and no set of that name
  exists on the host
- **THEN** the tool reports `set_not_found` with a reason naming the set and
  pointing at `list_sets`, and performs no search

### Requirement: Set-scope results are ordered and paginate per query-conventions

The set-scope result list SHALL paginate with `offset`, `limit`, and `total`
per query-conventions, ordered deterministically by package atom and then
repository name, so pages are stable for an unchanged set and tree and every
entry is reachable by advancing the offset.

#### Scenario: The first page of a large result

- **WHEN** the matching entries exceed the limit
- **THEN** the result carries the first page ordered by package atom and
  repository name, and the total

#### Scenario: The offset is beyond the end

- **WHEN** the offset reaches or passes the total
- **THEN** the result carries an empty page and the total

## MODIFIED Requirements

### Requirement: Search scope selects the tree, the installed database, or orphans

The tool SHALL accept an optional `scope` parameter: `tree` (the default),
`installed`, or `orphans`. `tree` behaves exactly as this capability's tree-scope
requirements describe, unchanged; `installed` searches the installed database;
`orphans` searches the installed database restricted to versions absent from
every configured tree. A `scope` value beginning with `@` instead names a
package set, covered by the set-scope requirements. The response SHALL echo
back the effective `scope`.

#### Scenario: The scope is omitted

- **WHEN** the caller omits `scope`
- **THEN** the search runs against the configured tree and the response echoes
  `scope` `"tree"`

#### Scenario: The installed scope is selected

- **WHEN** the caller passes `scope="installed"`
- **THEN** the search runs against the installed database and the response echoes
  `scope` `"installed"`

#### Scenario: The orphans scope is selected

- **WHEN** the caller passes `scope="orphans"`
- **THEN** the search runs against the installed versions absent from every tree
  and the response echoes `scope` `"orphans"`

### Requirement: An invalid scope is reported with the valid scopes

A `scope` value that is none of `tree`, `installed`, `orphans`, or an
`@`-prefixed package-set reference SHALL be reported as `invalid_scope` with
a reason and a `valid_scopes` list naming the three plain values — never
silently falling back to `tree`. The reason SHALL state that a value
beginning with `@` is a package-set reference and SHALL name `list_sets` as
the way to discover set names.

#### Scenario: An unrecognized scope is reported with the valid scopes

- **WHEN** the caller passes a `scope` value that is none of `tree`,
  `installed`, `orphans`, or an `@`-prefixed set reference
- **THEN** the tool reports `invalid_scope` with a reason and a `valid_scopes`
  list naming `tree`, `installed`, and `orphans`, and performs no search

#### Scenario: The reason teaches the set-reference convention

- **WHEN** the caller passes an unrecognized `scope` value
- **THEN** the reason states that values beginning with `@` are package-set
  references and names `list_sets`

#### Scenario: A bare set name is not silently treated as a set

- **WHEN** the caller passes the bare name of an existing set, such as
  `world`, without the `@` prefix
- **THEN** the tool reports `invalid_scope` and performs no search