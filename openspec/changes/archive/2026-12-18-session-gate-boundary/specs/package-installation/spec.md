# Spec Delta

## ADDED Requirements

### Requirement: Cancellations require a session and are journaled

`cancel_install` terminates the active run's process group and transitions the run's state — a host mutation in its own right. It SHALL follow the query-conventions session-gate convention: refusing with `no_active_session` when no session is active, and recording each successful cancellation in the session journal. A `no_active_run` response records nothing.

#### Scenario: A cancellation without a session is refused

- **WHEN** `cancel_install` is called while no session is active
- **THEN** the result reports `no_active_session` and the run is untouched

#### Scenario: A cancellation is journaled

- **GIVEN** an active session and a run in progress
- **WHEN** `cancel_install` cancels the run
- **THEN** the session journal carries the call record with the cancelled status and the terminated pid

#### Scenario: Cancelling a pretend run leaves a trace

- **GIVEN** an active session and a running pretend run, which carries no run record of its own
- **WHEN** `cancel_install` cancels it
- **THEN** the session journal carries the call record of the cancellation