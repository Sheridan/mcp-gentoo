# portage-environment Specification

## Purpose

Reports the host's effective Portage configuration — MAKEOPTS, FEATURES,
PORTAGE_CONFIGROOT and the rest — as a single structured, source-attributed
listing, so clients can answer configuration questions and debug surprises
without shell access.

## Requirements

### Requirement: The server exposes a whole-host configuration report

The server SHALL expose a tool that reports the host's effective Portage
configuration in one call: a list of variable entries sorted by variable name,
each entry carrying the variable's name, its effective value, and the sources
that mention it. The tool SHALL take no filtering parameters — a call returns
the complete report.

#### Scenario: A call returns the full report

- **WHEN** a client calls the tool
- **THEN** the result lists one entry per reported variable, sorted by name,
  each with a name, a value, and its sources

### Requirement: Scope covers file-based configuration and Portage-computed variables

The reported set SHALL include every variable that appears in a file-based
configuration layer — make.conf, make.globals, profile defaults, profile USE
settings, /etc/env.d — or that Portage injects into its own settings without a
file source, such as PORTAGE_CONFIGROOT, ROOT, or EPREFIX.

#### Scenario: A variable defined only in make.conf is reported

- **WHEN** a variable (e.g., MAKEOPTS) is defined in make.conf and nowhere else
- **THEN** the report carries it with make.conf among its sources

#### Scenario: A Portage-injected variable is reported

- **WHEN** a variable exists only because Portage computes it (e.g.,
  PORTAGE_CONFIGROOT) and no configuration file defines it
- **THEN** the report carries it, sourced as computed by Portage

### Requirement: Process-environment noise is excluded

A variable SHALL be excluded from the report when it exists only because the
server process exports it: present in the process environment, absent from
every file-based layer, and not injected by Portage.

#### Scenario: An exported non-configuration variable is absent

- **GIVEN** the server process exports a variable that no configuration file
  defines and Portage does not inject (e.g., a terminal-session variable)
- **WHEN** the tool runs
- **THEN** that variable does not appear in the report

#### Scenario: An exported variable that a file also defines is still reported

- **GIVEN** a variable the process environment exports and a configuration
  file also defines (e.g., CONFIG_PROTECT from /etc/env.d)
- **WHEN** the tool runs
- **THEN** the variable appears in the report with the file layer as its source

### Requirement: PORTAGE_REPOSITORIES is excluded

The report SHALL NOT include the PORTAGE_REPOSITORIES variable: its raw
repos.conf blob is deferred to a dedicated structured tool.

#### Scenario: The repositories blob stays out

- **WHEN** the host configuration defines PORTAGE_REPOSITORIES
- **THEN** the report does not carry it

### Requirement: Values are reported raw and complete

Every reported value SHALL be the effective value exactly as Portage computes
it — not interpreted, split, or truncated. A variable whose effective value is
the empty string SHALL be reported with an empty value and SHALL NOT be omitted.

#### Scenario: A long value arrives unmodified

- **WHEN** a reported variable holds a long or multi-line value (e.g., USE)
- **THEN** the entry carries the full value exactly as Portage computes it

#### Scenario: An empty value is shown, not hidden

- **WHEN** a reported variable's effective value is the empty string (e.g.,
  EPREFIX on a non-prefix host)
- **THEN** the entry appears with an empty value

### Requirement: Every mentioning source is attributed

Each entry SHALL list every source that mentions the variable — make.conf,
make.globals, profile, /etc/env.d, or computed by Portage — and SHALL NOT
reduce several sources to a single winning source.

#### Scenario: A variable from several layers lists them all

- **WHEN** a variable (e.g., FEATURES) is defined in make.conf and
  make.globals and injected by Portage
- **THEN** the entry lists all three sources

### Requirement: The report is read-only and fresh per call

The tool SHALL be read-only: it SHALL NOT modify host configuration or Portage
state. Each call SHALL reflect the configuration as of that call; results are
never cached across calls.

#### Scenario: An edit between calls shows up

- **GIVEN** a variable's value is changed in make.conf
- **WHEN** the tool is called again after the change
- **THEN** the report carries the new value

#### Scenario: The call changes nothing

- **WHEN** the tool completes
- **THEN** no host configuration file and no Portage database has been modified

### Requirement: Failures surface as call errors, never partial reports

The tool SHALL either return the complete report or fail the call; it SHALL NOT
return a partial list when the host configuration cannot be read.

#### Scenario: An unreadable configuration fails the call

- **WHEN** the host configuration cannot be read (Portage raises while
  building the settings)
- **THEN** the call fails with an error and no partial report is returned