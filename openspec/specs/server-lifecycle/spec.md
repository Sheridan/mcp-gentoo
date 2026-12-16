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