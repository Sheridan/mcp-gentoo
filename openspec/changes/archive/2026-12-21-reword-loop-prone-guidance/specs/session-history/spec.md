# Spec Delta

## MODIFIED Requirements

### Requirement: start_session opens the session and carries the annotation duty

`start_session` SHALL create the session directory under the journal root
as `<YYYY.MM.DD>/<HH.MM.SS.mmm>`, milliseconds zero-padded so session ids
sort chronologically — record the start time in `session.json`, and return
the session id together with English instruction text: the session spans
the user's whole request; `close_session` comes when the client is about to
report the request's completion, decided once and not re-verified; the
recording is automatic and the client writes no journal files; work
continuing after a close starts a new session; and any change whose purpose
is not evident from the change itself is commented via
`add_session_comment`, comments being accepted after the close as well.

#### Scenario: A session is started

- **WHEN** a client calls `start_session` and no session is active
- **THEN** a session directory `<YYYY.MM.DD>/<HH.MM.SS.mmm>` with
  zero-padded components is created, `session.json` records the start, and
  the result carries the session id `YYYY.MM.DD/HH.MM.SS.mmm` and the
  instruction text

#### Scenario: The date directory is created on demand

- **WHEN** a session starts on a date that has no directory yet
- **THEN** the date directory and the session directory beneath it are both
  created

#### Scenario: Directory names sort chronologically

- **WHEN** sessions are started minutes and hours apart
- **THEN** their session ids — the directories' relative paths — sorted
  lexicographically, are in the order the sessions were started

#### Scenario: The instruction text states a decisive close criterion

- **WHEN** a client calls `start_session` and no session is active
- **THEN** the instruction text states that the session spans the user's
  whole request, that `close_session` comes when reporting the request's
  completion without re-verification, that the recording is automatic and
  the client writes no journal files, and that work continuing after a
  close starts a new session