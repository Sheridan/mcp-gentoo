# Spec Delta

## MODIFIED Requirements

### Requirement: Search scope selects the tree, the installed database, or orphans

The tool SHALL accept an optional `scope` parameter: `tree` (the default),
`installed`, `orphans`, or `env`. `tree` behaves exactly as this capability's
tree-scope requirements describe, unchanged; `installed` searches the installed
database; `orphans` searches the installed database restricted to versions
absent from every configured tree. A `scope` value beginning with `@` instead
names a package set, covered by the set-scope requirements. The response SHALL
echo back the effective `scope`.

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

A `scope` value that is none of `tree`, `installed`, `orphans`, `env`, or an
`@`-prefixed package-set reference SHALL be reported as `invalid_scope` with
a reason and a `valid_scopes` list naming the four plain values — never silently
falling back to `tree`. The reason SHALL state that a value beginning with `@`
is a package-set reference and SHALL name `list_sets` as the way to discover set
names.

#### Scenario: An unrecognized scope is reported with the valid scopes

- **WHEN** the caller passes a `scope` value that is none of `tree`,
  `installed`, `orphans`, `env`, or an `@`-prefixed set reference
- **THEN** the tool reports `invalid_scope` with a reason and a `valid_scopes`
  list naming `tree`, `installed`, `orphans`, and `env`, and performs no search

#### Scenario: The reason teaches the set-reference convention

- **WHEN** the caller passes an unrecognized `scope` value
- **THEN** the reason states that values beginning with `@` are package-set
  references and names `list_sets`

#### Scenario: A bare set name is not silently treated as a set

- **WHEN** the caller passes the bare name of an existing set, such as
  `world`, without the `@` prefix
- **THEN** the tool reports `invalid_scope` and performs no search

## ADDED Requirements

### Requirement: Env scope searches the configured package.env records

A `scope` value of `env` SHALL search the host's configured
`/etc/portage/package.env` records rather than the package tree or the installed
database, reporting one entry per matching record — the atom as written and its
env names. The optional pattern (a case-sensitive regular expression,
query-conventions) matches a record's atom or any of its env names; when omitted,
every configured record is listed. The response SHALL echo back `scope` `"env"`.

#### Scenario: The env scope is selected

- **WHEN** the caller passes `scope="env"`
- **THEN** the search runs against the configured `package.env` records and the
  response echoes `scope` `"env"`

#### Scenario: A record matches by its atom

- **WHEN** the pattern matches part of a record's atom
- **THEN** that record is reported with its atom and env names

#### Scenario: A record matches by an env name

- **WHEN** the pattern matches one of a record's env names
- **THEN** that record is reported

#### Scenario: An omitted pattern lists every record

- **WHEN** the caller omits `pattern` with `scope="env"`
- **THEN** the result lists every configured `package.env` record, paginated

#### Scenario: A hand-written wildcard record is reported

- **GIVEN** the configuration carries a `category/*` or `*/*` record
- **WHEN** the env scope runs and the pattern matches it
- **THEN** that record is reported like any other

#### Scenario: An invalid pattern is reported

- **WHEN** the caller passes a pattern that cannot compile with `scope="env"`
- **THEN** the tool reports `invalid_pattern` with a reason and performs no search

### Requirement: Env-scope results are ordered and paginate per query-conventions

The env-scope result list SHALL paginate with `offset`, `limit`, and `total` per
query-conventions, ordered deterministically by record atom and then env name, so
pages are stable for an unchanged configuration and every entry is reachable by
advancing the offset. When no record matches, the result SHALL carry an empty
list, a total of 0, and a reason — empty is never an error.

#### Scenario: The first page of a large result

- **WHEN** the matching records exceed the limit
- **THEN** the result carries the first page ordered by record atom and env name,
  and the total

#### Scenario: The offset is beyond the end

- **WHEN** the offset reaches or passes the total
- **THEN** the result carries an empty page and the total

#### Scenario: Nothing matches

- **WHEN** no configured record's atom and no env name matches the pattern
- **THEN** the result carries an empty list, a total of 0, and a reason stating
  that nothing matched