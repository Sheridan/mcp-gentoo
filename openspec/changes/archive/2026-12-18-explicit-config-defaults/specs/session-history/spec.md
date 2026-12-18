# Spec Delta

## MODIFIED Requirements

### Requirement: A session lives a day past its last write

A session SHALL be active only when it is the most recent session directory by path, is not closed, and its newest file was modified within the configured liveness window — one day in the shipped configuration. After a restart the server SHALL adopt the most recent qualifying session as active — liveness keys on session ids and file modification times, never on create time, which the host does not expose reliably. A comment added to an older closed session SHALL NOT make it active.

#### Scenario: A fresh session accepts mutations

- **WHEN** the most recent session is unclosed and its newest file was
  modified an hour ago
- **THEN** the session is active and mutations record into it

#### Scenario: A lapsed session refuses mutations

- **WHEN** the most recent session is unclosed but its newest file was
  modified 25 hours ago
- **THEN** no session is active and a mutation refuses with
  `no_active_session`

#### Scenario: A restart adopts the fresh session

- **WHEN** the server restarts while the most recent session is unclosed and
  its newest file was modified an hour ago
- **THEN** that session is active and further mutations record into it

#### Scenario: A late comment does not revive a closed session

- **WHEN** `add_session_comment` writes into an older closed session
- **THEN** the comment is stored and the session does not become active