# Spec Delta

## MODIFIED Requirements

### Requirement: Configuration records are consolidated automatically

After any successful write, each targeted atom SHALL carry at most one
record in the canonical file `/etc/portage/package.license/<category>`;
records for the same atom in other configuration files SHALL be consolidated
there and removed from their original location, reported under
`consolidated_from` with file and line. Untouched atoms' records SHALL be
left alone. A wildcard record SHALL never be merged or moved unless it is
itself a targeted atom or a single-file migration splits it.

#### Scenario: Scattered records are consolidated

- **WHEN** an atom has records in two configuration files and a write targets it
- **THEN** one merged record remains in the canonical category file
- **AND** the result reports the source files under `consolidated_from`

#### Scenario: Untouched atoms are left alone

- **WHEN** a write targets one atom
- **THEN** records of other atoms in any configuration file remain as they were

#### Scenario: A targeted wildcard record is consolidated

- **WHEN** a write targets a wildcard atom such as `dev-libs/*` and that
  atom has records in more than one configuration file
- **THEN** those records are consolidated into the canonical category file
  like any other atom