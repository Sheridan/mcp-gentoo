# package-search Specification

## Purpose

Package search finds the packages whose name or version description matches a
search string, reporting one entry per (repository, package) pair — each
repository whose copy matches — with no version in the results.

## Requirements

### Requirement: Search matches names or version descriptions

The tool SHALL accept a required search pattern — a case-sensitive regular
expression with search semantics (query-conventions) — and report a package
when the pattern matches the package atom `category/package` or the
`DESCRIPTION` recorded for any version of that package in a repository. A
pattern that cannot compile SHALL be reported as `invalid_pattern` with a
reason.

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