# Spec Delta

## MODIFIED Requirements

### Requirement: Consolidation-unsafe make.conf is refused without changes

A global call SHALL be refused with `make_conf_ambiguous`, leaving the file
untouched, when consolidating the `USE` assignments would change what the
file expands to: a variable referenced inside a `USE` value that `make.conf`
assigns between the `USE` assignments, or a non-`USE` line between `USE`
assignments referencing `${USE}`. A variable assigned before the first or
after the last `USE` assignment is position-independent and does not block
consolidation.

#### Scenario: A position-dependent reference blocks consolidation

- **WHEN** a `USE` value references a variable that `make.conf` assigns
  between the `USE` assignments
- **THEN** the result reports `make_conf_ambiguous` naming the reference
- **AND** the file is unchanged

#### Scenario: A reference after the last USE does not block

- **WHEN** a `USE` value references a variable that `make.conf` assigns only
  after the last `USE` assignment
- **THEN** the reference does not block consolidation and the write proceeds

#### Scenario: An interleaved USE reference blocks consolidation

- **WHEN** a non-`USE` line between `USE` assignments references `${USE}`
- **THEN** the result reports `make_conf_ambiguous` naming the line
- **AND** the file is unchanged