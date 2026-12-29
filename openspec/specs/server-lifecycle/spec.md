# server-lifecycle Specification

## Purpose

Governs how the running service handles termination: draining open streams on a
shutdown signal, rejecting new MCP work during the drain, waiting for in-flight
tool calls, and exiting promptly when idle — so `systemctl restart` returns in
seconds instead of hanging until a timeout kills it.

## Requirements

### Requirement: Open MCP streams end on a shutdown signal

When the service receives SIGTERM or SIGINT, it SHALL end every open standalone
SSE stream on the `/mcp` endpoint immediately. Ending SHALL NOT wait for the
client to disconnect or for a session idle timeout to expire.

#### Scenario: Client stream ends on restart

- **GIVEN** a connected client holds an open SSE stream on `/mcp`
- **WHEN** the service receives SIGTERM
- **THEN** the server ends the stream without waiting for the client to
  disconnect
- **AND** the service proceeds to shut down

### Requirement: New MCP requests are rejected during the drain

After a shutdown signal and before the process exits, the service SHALL reject
every new request to the `/mcp` endpoint — GET and POST alike — with HTTP
`503 Service Unavailable`. A rejected request SHALL NOT be queued or served.

#### Scenario: New GET during the drain

- **GIVEN** the service has received SIGTERM and has not yet exited
- **WHEN** a client sends a new GET request to `/mcp`
- **THEN** the server answers `503 Service Unavailable`

#### Scenario: New POST during the drain

- **GIVEN** the service has received SIGTERM and has not yet exited
- **WHEN** a client sends a new POST request to `/mcp`
- **THEN** the server answers `503 Service Unavailable`
- **AND** no tool handler is invoked for it

### Requirement: In-flight tool calls complete before exit

The service SHALL complete every `/mcp` request that was in flight when the
shutdown signal arrived — including a long-running tool call — and SHALL
deliver its response before the process exits.

#### Scenario: Long tool call in flight during restart

- **GIVEN** a tool call is still being served when the service receives
  SIGTERM
- **WHEN** the tool call finishes
- **THEN** its response is delivered to the client
- **AND** the service exits afterwards

#### Scenario: In-flight call fails during the drain

- **GIVEN** a tool call in flight when SIGTERM arrives raises an error
- **WHEN** the error is produced
- **THEN** the error response is delivered
- **AND** the service proceeds to exit

### Requirement: Exit is immediate when idle

When no `/mcp` request is in flight at the time of the shutdown signal, the
service SHALL exit without waiting for idle or keep-alive connections to close
on their own.

#### Scenario: Restart with only idle clients connected

- **GIVEN** clients are connected but no request is in flight
- **WHEN** the service receives SIGTERM
- **THEN** the process exits well within systemd's stop timeout

### Requirement: The systemd stop timeout remains the cap

The deployment SHALL NOT extend or remove systemd's stop timeout for this
behavior. A tool call still running when the stop timeout expires is killed by
systemd; the asynchronous install-run model tolerates this, and the run is
detected and repaired by the next call after the restart.

#### Scenario: Tool call outlives the stop timeout

- **GIVEN** a tool call is still running 90 seconds after SIGTERM
- **WHEN** systemd's stop timeout expires
- **THEN** the service process is killed by systemd
- **AND** after the restart, the interrupted run is reported as orphaned or
  repaired by a repeat call, per the install-run model

### Requirement: Drain events are logged to stderr

The service SHALL log the start of a drain through its existing stderr logging,
naming what was ended and what is being waited for. The record follows the
project's level taxonomy (ADR 0018).

#### Scenario: Drain of open streams is journaled

- **WHEN** the service receives SIGTERM with streams open or requests in
  flight
- **THEN** an INFO record appears in the journal naming the drain and its
  counts

### Requirement: A shutdown interrupt interrupts the tracked active runs

On a shutdown signal, when the service tracks an active run — a package run
or a repository synchronization — it SHALL interrupt it before exiting: the
run's journal record SHALL be finalized with an `interrupted` result, and the
run's whole process group SHALL be terminated before the process exits,
bounded by a short grace period. When no run is tracked, the service SHALL
exit per the idle rule.

#### Scenario: Stop during a package run

- **GIVEN** a package run is in flight
- **WHEN** the service receives SIGTERM
- **THEN** the run's journal record carries `finished` true with the
  `interrupted` result
- **AND** the run's process group is dead before the service process exits

#### Scenario: Stop during a synchronization

- **GIVEN** a repository synchronization is in flight
- **WHEN** the service receives SIGTERM
- **THEN** the sync's journal record carries the `interrupted` result and the
  sync process group is dead before the process exits

#### Scenario: The stop stays fast during a long run

- **GIVEN** a run that would take far longer than the stop timeout to finish
  is in flight
- **WHEN** `systemctl stop` is issued
- **THEN** the service exits within the kill grace plus a short confirmation —
  well inside systemd's stop timeout — without waiting for the run

#### Scenario: Stop with no run tracked

- **WHEN** the service receives SIGTERM with no run tracked
- **THEN** it exits per the idle-exit requirement without interrupt work

#### Scenario: An unwritable journal does not hold the interrupt

- **GIVEN** the journal cannot be written at stop time
- **WHEN** the shutdown interrupt runs
- **THEN** the failure is logged at warning level, the run's process group is
  still terminated, and the service still exits