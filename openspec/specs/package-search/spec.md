# package-search Specification

## Purpose

Package search finds the packages whose name or version description matches a
search string, reporting one entry per (repository, package) pair — each
repository whose copy matches — with no version in the results.

## Requirements

### Requirement: Search matches names or version descriptions

The tool SHALL accept an optional search pattern — a case-sensitive regular
expression with search semantics (query-conventions) — and report a package when
the pattern matches the package atom `category/package` or the `DESCRIPTION`
recorded for any version of that package in a repository. A pattern that cannot
compile SHALL be reported as `invalid_pattern` with a reason.

#### Scenario: The atom matches

- **WHEN** the pattern matches part of a package atom
- **THEN** the package is reported

#### Scenario: A version description matches

- **WHEN** the pattern matches the DESCRIPTION recorded for any version of a
  package
- **THEN** the package is reported

#### Scenario: An invalid pattern is reported

- **WHEN** the caller passes a pattern that cannot compile
- **THEN** the tool reports `invalid_pattern` with a reason

### Requirement: Each matching repository copy is reported as one entry

The result SHALL carry one entry per (repository, package) pair whose copy
matches: each entry names the repository providing the copy and the
`category/package` atom, without a version. A package present in several
configured repositories SHALL be reported once per repository whose copy
matches.

#### Scenario: A matching package exists in one repository

- **WHEN** a matching package is present in a single repository
- **THEN** the result carries one entry naming that repository

#### Scenario: A package present in several repositories matches by name

- **WHEN** a package whose atom matches is present in more than one configured
  repository
- **THEN** the result carries one entry per repository providing it

### Requirement: Repository copies are evaluated independently

A repository copy SHALL be reported only when the pattern matches that copy —
its atom or the DESCRIPTION of one of its versions; a copy that matches
nothing SHALL NOT be reported, even when another repository's copy of the same
package does match.

#### Scenario: The matching description exists in one repository only

- **WHEN** the pattern matches a DESCRIPTION recorded only in the copy of one
  repository, while another repository carries the same package without that
  description
- **THEN** the result carries only the entry of the repository whose copy
  matches

### Requirement: Results are ordered and paginate per query-conventions

The result list SHALL paginate with `offset`, `limit`, and `total` per
query-conventions, ordered deterministically by package atom and then
repository name, so pages are stable for an unchanged tree and every entry is
reachable by advancing the offset.

#### Scenario: The first page of a large result

- **WHEN** the matching entries exceed the limit
- **THEN** the result carries the first page ordered by package atom and
  repository name, and the total

#### Scenario: The offset is beyond the end

- **WHEN** the offset reaches or passes the total
- **THEN** the result carries an empty page and the total

### Requirement: Unreadable versions are reported, never silently skipped

A version whose metadata cannot be read SHALL be listed explicitly with the
repository it belongs to and a reason. An unreadable version SHALL NOT hide a
matching copy in another repository, and a name match SHALL NOT depend on
readable metadata.

#### Scenario: An unreadable copy beside a matching copy

- **WHEN** one repository's copy of a package has an unreadable version and
  another repository's copy matches the pattern
- **THEN** the matching entry is reported and the unreadable version is listed
  with its reason

#### Scenario: A name matches although every version is unreadable

- **WHEN** every version of a package is unreadable in its repository but the
  package atom matches the pattern
- **THEN** the entry is still reported and the unreadable versions are listed

### Requirement: A pattern that matches nothing is a successful empty result

When no package matches, the tool SHALL return an empty result list with a
total of 0 and a reason — empty is never an error.

#### Scenario: Nothing matches

- **WHEN** no package atom and no version description matches the pattern
- **THEN** the result carries an empty list, a total of 0, and a reason
  stating that nothing matched

### Requirement: Package search never changes the system

Package search SHALL be read only. It SHALL NOT install, remove, merge,
unmerge, sync, or otherwise modify the package database, the tree, or the
system.

#### Scenario: Search is performed

- **WHEN** the tool is called
- **THEN** no package state changes as a result
- **AND** no lock is held on the package database after the call returns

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

### Requirement: An omitted pattern lists every package in the selected scope

The `pattern` parameter is optional. When the caller omits it, the tool SHALL
list every package in the selected scope without performing any matching; the
result paginates per query-conventions like any other result. A pattern that is
present keeps its matching meaning within the selected scope.

#### Scenario: The tree scope lists every package

- **WHEN** the caller omits `pattern` with `scope="tree"`
- **THEN** the result lists every `(repository, package)` pair in the configured
  trees, paginated

#### Scenario: The installed scope lists every installed package

- **WHEN** the caller omits `pattern` with `scope="installed"`
- **THEN** the result lists every installed package with its installed versions,
  paginated

#### Scenario: The orphans scope lists every orphan package

- **WHEN** the caller omits `pattern` with `scope="orphans"`
- **THEN** the result lists every installed package that has at least one version
  absent from every tree, with its orphan versions, paginated

### Requirement: Installed scope matches installed packages by name or description

The installed scope SHALL enumerate the installed database and report an
installed package when the pattern matches that package's atom `category/package`
or the `DESCRIPTION` recorded for any of that package's installed versions. An
installed package that is present in no configured tree SHALL be reported just
like one that is present.

#### Scenario: An installed package's atom matches

- **WHEN** the pattern matches part of an installed package's atom
- **THEN** that package is reported

#### Scenario: An installed version's description matches

- **WHEN** the pattern matches the DESCRIPTION recorded for any installed
  version of a package
- **THEN** that package is reported

#### Scenario: An orphan installed package matches

- **GIVEN** an installed package that is present in no configured tree
- **WHEN** the pattern matches that package
- **THEN** the package is still reported

### Requirement: Installed-scope results report packages with their installed versions

The installed-scope result SHALL carry one entry per matching installed package.
Each entry SHALL carry the `package` atom and the `versions` installed for that
package, ordered by Gentoo version semantics. An entry SHALL NOT carry a
repository: the installed database does not attribute packages to repositories,
so the package is the honest unit.

#### Scenario: A matching installed package is reported with its versions

- **WHEN** an installed package matches
- **THEN** the entry carries the package atom and the versions installed for it

#### Scenario: Several installed versions are listed

- **GIVEN** a package with more than one installed version
- **WHEN** the package matches
- **THEN** every installed version of that package is listed in version order

### Requirement: Installed-scope results are ordered and paginate per query-conventions

The installed-scope result list SHALL paginate with `offset`, `limit`, and
`total` per query-conventions, ordered deterministically by package atom, so
pages are stable for an unchanged installed database and every entry is
reachable by advancing the offset.

#### Scenario: The first page of a large result

- **WHEN** the matching installed entries exceed the limit
- **THEN** the result carries the first page ordered by package atom and the
  total

#### Scenario: The offset is beyond the end

- **WHEN** the offset reaches or passes the total
- **THEN** the result carries an empty page and the total

#### Scenario: Nothing installed matches

- **WHEN** no installed package atom and no installed version description
  matches the pattern
- **THEN** the result carries an empty list, a total of 0, and a reason stating
  that nothing matched

### Requirement: Unreadable installed versions are reported, never silently skipped

An installed version whose metadata cannot be read SHALL be listed explicitly,
identifying the version and carrying a reason. An unreadable version SHALL NOT
hide a matching package, and a name match SHALL NOT depend on readable metadata.

#### Scenario: An unreadable version is listed

- **WHEN** an installed version's metadata cannot be read
- **THEN** it is listed with the version and a reason instead of being omitted

#### Scenario: A name matches although every version is unreadable

- **GIVEN** a package whose every installed version is unreadable
- **WHEN** the package atom matches the pattern
- **THEN** the entry is still reported and the unreadable versions are listed

### Requirement: Orphans scope reports installed versions absent from every tree

The orphans scope SHALL report an installed package when it has at least one
installed version absent from every configured tree, and that package's reported
`versions` SHALL be exactly its orphan versions — the installed versions absent
from every tree. A package whose every installed version is present in a tree
SHALL NOT be reported. When a pattern is present, the package matches when the
pattern matches its atom or the `DESCRIPTION` of any of its orphan versions.

#### Scenario: A package with an orphan version is reported with that version

- **GIVEN** a package with several installed versions, at least one absent from
  every tree
- **WHEN** the orphans scope runs
- **THEN** the package is reported with exactly its absent versions

#### Scenario: A fully orphan package is reported with all its versions

- **GIVEN** a package present in no configured tree
- **WHEN** the orphans scope runs
- **THEN** the package is reported with all of its installed versions

#### Scenario: A package fully present in the trees is not reported

- **GIVEN** a package whose every installed version is present in a tree
- **WHEN** the orphans scope runs
- **THEN** the package is not reported

#### Scenario: A pattern matches an orphan version's description

- **GIVEN** a package with an orphan version whose DESCRIPTION matches the
  pattern
- **WHEN** the orphans scope runs with that pattern
- **THEN** the package is reported

### Requirement: Orphans-scope results are ordered and paginate per query-conventions

The orphans-scope result list SHALL paginate with `offset`, `limit`, and `total`
per query-conventions, ordered deterministically by package atom, so pages are
stable for an unchanged installed database and every entry is reachable by
advancing the offset.

#### Scenario: The first page of a large result

- **WHEN** the matching orphan entries exceed the limit
- **THEN** the result carries the first page ordered by package atom and the
  total

#### Scenario: Nothing is orphaned

- **WHEN** no installed package has a version absent from every tree
- **THEN** the result carries an empty list, a total of 0, and a reason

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
