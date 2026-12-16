# Spec Delta

## MODIFIED Requirements

### Requirement: Tree-reading tools refuse while a synchronization runs

While a repository synchronization is in progress, a tool that reads the
package tree SHALL refuse the call with a `sync_in_progress` status and a
reason, rather than return a view of a tree that is being modified. Reading
the tree to validate input counts as reading it, even when the mutation
target is configuration. A tool that reads only configuration or the network
SHALL remain callable. This refusal is one shared convention defined here,
not restated per tool.

#### Scenario: A tree-reading tool is called during a sync

- **WHEN** a client calls a tool that reads the package tree — package
  inspection, search, dependencies, USE-flag listing, or tree-resolving set
  membership — while a synchronization is running
- **THEN** the tool returns a `sync_in_progress` status with a reason and reads
  no tree data

#### Scenario: A configuration-targeted write validated against the tree is called during a sync

- **WHEN** a client calls a tool whose mutation target is configuration but
  whose input validation reads the package tree — a license write validated
  against the repositories' license inventory, a profile switch validated
  against the tree's declarations — while a synchronization is running
- **THEN** the tool returns a `sync_in_progress` status with a reason and
  mutates nothing

#### Scenario: A configuration-only tool is called during a sync

- **WHEN** a client calls a tool that reads only configuration or the network —
  the host configuration report, the installed-repository list, the
  available-repository catalog, or sync status — while a synchronization is
  running
- **THEN** the tool proceeds normally