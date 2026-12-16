# Spec Delta

## ADDED Requirements

### Requirement: Each version reports the env files that apply to it

Every version in the result SHALL report the env files that apply to that version
on the server host — the env names of every `package.env` record matching it, in
cumulative application order — matched as Portage itself matches configuration
atoms to versions. A version no env applies to SHALL report an empty list and is
still returned. These fields report which env files apply; the enabled and
disabled USE-flag fields remain the host baseline and no per-package USE
resolution is introduced.

#### Scenario: A version-pinned env applies to its version only

- **GIVEN** the configuration carries `=category/package-1.2 X` and the result
  includes version 1.2 and other versions
- **WHEN** the tool runs
- **THEN** only the 1.2 entry lists `X` among its env files
- **AND** the other versions report an empty env list

#### Scenario: A bare package env applies to every version

- **GIVEN** the configuration carries `category/package X`
- **WHEN** the tool runs
- **THEN** every version's entry lists `X` among its env files

#### Scenario: A category wildcard env applies to the category

- **GIVEN** the configuration carries `dev-libs/* X` and the inspected package is
  in `dev-libs`
- **WHEN** the tool runs
- **THEN** every version's entry lists `X` among its env files

#### Scenario: A global env applies to every version

- **GIVEN** the configuration carries `*/* X`
- **WHEN** the tool runs
- **THEN** every version's entry lists `X` among its env files

#### Scenario: Multiple matching records apply cumulatively in order

- **GIVEN** the configuration carries `=category/package-1.2 A`,
  `category/package B`, and `*/* C`
- **WHEN** the tool inspects version 1.2
- **THEN** that version's entry lists the env files A, B, C in cumulative
  application order

#### Scenario: A version no env applies to reports an empty list

- **WHEN** no configuration record matches the version
- **THEN** the entry reports an empty env list
- **AND** the entry is still returned