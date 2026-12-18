# Spec Delta

## MODIFIED Requirements

### Requirement: get_config_update_draft produces a marker draft under scratch

`get_config_update_draft` SHALL generate a two-way merge draft under the scratch root: identical regions pass through unchanged, diverging regions become conflict-marker blocks naming the current and update sides. The response SHALL carry the draft path, the marker-block count, and a cleanup hint; no host state outside the scratch root SHALL change. Missing pending files SHALL be refused with `no_pending_update`; a protected scratch root SHALL be refused.

#### Scenario: A draft is generated

- **WHEN** the tool is called for a conflict whose two sides diverge in one region
- **THEN** the draft passes identical regions through and marks the diverging region with current/update blocks

#### Scenario: The scratch root is protected

- **WHEN** the configured scratch root falls under a protected path
- **THEN** the call is refused with a reason and no draft is written

### Requirement: update_package_configuration requires a session and journals resolutions

`update_package_configuration` SHALL apply the query-conventions session-gate convention to its resolutions — the shared refusal and journaling duty, not restated here. Its journal delta: the optional `notes` parameter SHALL be carried in the journal entry when provided.

#### Scenario: Resolution without a session

- **WHEN** the resolver is called while no session is active
- **THEN** the response reports `no_active_session` and nothing changes

#### Scenario: A resolution is journaled

- **GIVEN** an active session
- **WHEN** a resolution succeeds with notes
- **THEN** the journal carries the tool, the parameters including the notes, and the response

## ADDED Requirements

### Requirement: Drafts require an active session and are journaled

`get_config_update_draft` writes a draft file under the scratch root and SHALL follow the query-conventions session-gate convention: refusing with `no_active_session` when no session is active, and recording each successful draft in the session journal.

#### Scenario: A draft without a session is refused

- **WHEN** the tool is called while no session is active
- **THEN** the result reports `no_active_session` and no draft is written

#### Scenario: A draft is journaled

- **GIVEN** an active session
- **WHEN** a draft is generated successfully
- **THEN** the session journal carries the call record naming the draft path