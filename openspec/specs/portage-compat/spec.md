# portage-compat Specification

## Purpose

Verifies that the host's Portage Python API still satisfies the call
contracts this service depends on — before the server serves and visibly at
the call sites — so a Portage update produces a clear refusal to start or a
clear journal warning instead of an opaque failure or a silently wrong answer.

## Requirements

### Requirement: The server verifies Portage compatibility before serving

The server SHALL verify that the installed Portage satisfies the recorded
call-contract manifest before it builds the server, warms up, or binds a
socket. The criterion SHALL be the call contracts — the symbols and
parameters the service's call sites actually use — not Portage version
numbers, which SHALL be reported as context only.

#### Scenario: Compatible host starts normally

- **GIVEN** a host whose Portage satisfies every contract in the manifest
- **WHEN** the server starts
- **THEN** the verification passes silently and the server proceeds to build,
  warm up, and serve

#### Scenario: Incompatible host refuses to start

- **GIVEN** a host whose Portage violates at least one contract in the manifest
- **WHEN** the server starts
- **THEN** the process exits non-zero, logs the report to stderr, and no
  socket is ever bound

#### Scenario: Contract holds across a version change

- **GIVEN** a Portage release that added an optional parameter to a contract
  symbol while every required parameter and kind remains intact
- **WHEN** the verification runs
- **THEN** it passes, because the criterion is the call contract, not the
  version number

### Requirement: A failed verification reports every discrepancy with a clear reason

On failure the verification SHALL collect all discrepancies in a single pass
and emit one report to stderr. Each discrepancy SHALL name the symbol, the
expected contract, the observed state, and the capability the mismatch
affects. The report SHALL also carry the host's Portage version, the Portage
version the contracts were verified against, and a remediation hint.

#### Scenario: Several broken symbols produce one complete report

- **GIVEN** a Portage that violates two contracts in the manifest
- **WHEN** the verification runs
- **THEN** the report lists both discrepancies, each with symbol, expected
  contract, observed state, and affected capability — collected in one pass,
  not one per run

#### Scenario: The report tells the administrator what to do

- **WHEN** the failure report is emitted
- **THEN** it states the host's Portage version, the version the contracts
  were verified against, and a remediation hint (for example
  `emerge --sync && emerge -u sys-apps/portage`, or pinning the package)

### Requirement: The verification itself never crashes

A check that cannot be performed — a missing symbol, an introspection error
— SHALL be recorded as a discrepancy instead of aborting the verification.
The verification SHALL complete every manifest entry before reporting. One
carve-out, as a warning rather than a discrepancy: when the host's own
configuration (for example a `make.conf` the settings loader rejects) breaks
the settings probe, the settings-dependent entries SHALL be skipped and the
gate SHALL pass with the warning logged.

#### Scenario: Introspection failure becomes a discrepancy

- **GIVEN** a Portage symbol whose signature cannot be introspected
- **WHEN** the verification reaches that entry
- **THEN** it records a "could not verify" discrepancy naming the symbol and
  continues with the remaining entries

#### Scenario: A host configuration error skips the settings tier

- **GIVEN** a `make.conf` the Portage settings loader rejects
- **WHEN** the verification reaches the settings-dependent manifest entries
- **THEN** it logs a warning, skips those entries without recording
  discrepancies, and completes the remaining entries

### Requirement: Runtime API drift is visible while data errors stay silent

Facade call sites SHALL distinguish expected Portage data errors (for example
missing metadata on a broken ebuild) from API-drift exceptions (`NameError`,
`AttributeError`, `TypeError`, `ImportError`). Data errors SHALL keep their
current quiet degradation. A drift exception SHALL be logged as a warning
carrying the exception class and the call context, and the degraded result
SHALL be unchanged.

#### Scenario: A data error stays quiet

- **GIVEN** a call that raises `PortageKeyError` or `CorruptionKeyError`
  because the host's ebuild data is broken
- **WHEN** the facade handles the failure
- **THEN** the call returns its degraded value without a warning, exactly as
  before

#### Scenario: A drift exception reaches the journal

- **GIVEN** a call that raises `AttributeError` or `TypeError` because the
  installed Portage moved or reshaped the API
- **WHEN** the facade handles the failure
- **THEN** a warning is logged with the exception class and the call context,
  and the tool still returns its degraded result

### Requirement: make doctor checks the same manifest

The preflight environment check (`make doctor`) SHALL verify the same
call-contract manifest as the startup verification and report discrepancies
in the same format, so drift is visible in the development environment
before deployment.

#### Scenario: Doctor catches drift without starting the server

- **GIVEN** a development environment whose Portage violates a manifest
  contract
- **WHEN** `make doctor` runs
- **THEN** it fails with the discrepancy report, without the server starting
