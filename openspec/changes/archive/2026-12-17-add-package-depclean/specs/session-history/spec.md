# Spec Delta

## ADDED Requirements

### Requirement: Asynchronous planning calls are finalized by the worker at the run's end

A planning call that returns before its work completes — the depclean check —
SHALL be recorded in the session's journal unfinished with its immediate
result, and its worker SHALL finalize the record in place exactly once at the
run's end with the terminal decision: the full decision snapshot on success,
the failure result on failure. Like every planning call, a refused start
records nothing.

#### Scenario: An asynchronous planner records unfinished at start

- **WHEN** `depclean_check` starts inside an active session
- **THEN** the journal entry carries `finished` false with the immediate started result

#### Scenario: The worker finalizes the planner record with the snapshot

- **GIVEN** a depclean check whose planner run completed with removal targets
- **WHEN** the run ends
- **THEN** the journal entry carries `finished` true with the full per-target file snapshot

#### Scenario: A failed planner run finalizes with its failure

- **GIVEN** a depclean check whose planner run failed
- **WHEN** the run ends
- **THEN** the journal entry carries `finished` true with the failure result