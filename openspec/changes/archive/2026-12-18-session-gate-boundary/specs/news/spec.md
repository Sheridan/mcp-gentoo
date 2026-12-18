# Spec Delta

## ADDED Requirements

### Requirement: Mark tools require an active session and journal their marks

`mark_news_read` and `mark_news_unread` move names between the repository's GLEP 42 state lists under `/var/lib/gentoo/news` — persistent host state written under the Portage lock. They SHALL follow the query-conventions session-gate convention: refusing with `no_active_session` when no session is active, and recording each successful mark in the session journal.

#### Scenario: A mark without a session is refused

- **WHEN** a client calls `mark_news_read` or `mark_news_unread` while no session is active
- **THEN** the result reports `no_active_session` and no state list is modified

#### Scenario: A mark is journaled

- **GIVEN** an active session
- **WHEN** `mark_news_read` succeeds
- **THEN** the session journal carries the call record with the applied and rejected items