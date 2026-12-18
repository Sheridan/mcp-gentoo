# Spec Delta

## ADDED Requirements

### Requirement: Extraction requires an active session and journals its result

`extract_package_source` writes to the host — under the scratch root and, through the Portage fetch, to DISTDIR. It SHALL follow the query-conventions session-gate convention: refusing with `no_active_session` when no session is active, and recording each successful extraction in the session journal. The record carries the returned accounting — paths, sizes, and file counts — keeping scratch writes discoverable for cleanup.

#### Scenario: Extraction without a session is refused

- **WHEN** a client calls `extract_package_source` while no session is active
- **THEN** the result reports `no_active_session` and nothing is downloaded or extracted

#### Scenario: An extraction is journaled

- **GIVEN** an active session
- **WHEN** an extraction succeeds
- **THEN** the session journal carries the call record with the per-distfile accounting the response returned