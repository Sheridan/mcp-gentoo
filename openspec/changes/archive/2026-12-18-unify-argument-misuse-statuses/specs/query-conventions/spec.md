# Spec Delta

## ADDED Requirements

### Requirement: Argument misuse refuses with a status and a reason, never as an exception

A tool SHALL refuse an argument it cannot honor from caller-controllable input — a value outside an accepted domain, a combination of mutually exclusive parameters — by returning a failure status and a human- and LLM-readable reason in its ordinary result, never by raising an exception. The `is_error` surface stays bounded to what no tool controls: a schema type failure and an unexpected server fault. A refused call performs no work.

#### Scenario: An out-of-domain value refuses with a status

- **WHEN** a client passes an argument outside the tool's accepted domain
- **THEN** the result is an ordinary result carrying the domain's failure status and a reason naming the offending argument — never an `is_error` result

#### Scenario: A wrongly typed argument stays with the schema layer

- **WHEN** a client passes an argument whose JSON type fails the tool's input schema
- **THEN** the call is reported as an `is_error` result carrying the schema message, and the tool handler never runs

#### Scenario: A server fault is not a refusal

- **WHEN** a tool fails for a reason the caller did not control
- **THEN** the call surfaces as an error and the server logs the fault — a fault never masquerades as a status refusal

### Requirement: Pagination arguments outside their domain refuse with invalid_page

The pagination domain — `offset` at least 0, `limit` at least 1 — SHALL refuse a violation with `invalid_page` and a reason naming the offending argument and its received value. This refusal is one shared convention defined here, not restated per tool: every tool that paginates refuses alike.

#### Scenario: A negative offset refuses

- **WHEN** a client passes a negative `offset` to a paginated tool
- **THEN** the result carries status `invalid_page` with a reason naming the offset and its value

#### Scenario: A zero limit refuses

- **WHEN** a client passes `limit` 0
- **THEN** the result carries status `invalid_page` with a reason naming the limit

#### Scenario: In-domain arguments proceed

- **WHEN** `offset` and `limit` are within the domain
- **THEN** the tool proceeds and paginates as usual

### Requirement: Read-window arguments outside their domain refuse with invalid_chunk

The read-window domain — `mode` one of full, head, tail, range; `lines` at least 1; `start_line` required in range mode, at least 1, and refused with any other mode — SHALL refuse a violation with `invalid_chunk` and a reason naming the offending argument. One shared convention across every tool offering the read tool's content modes, not restated per tool.

#### Scenario: An unknown mode refuses

- **WHEN** a client passes a `mode` outside full, head, tail, and range to a read-window tool
- **THEN** the result carries status `invalid_chunk` naming the mode and the accepted set

#### Scenario: A zero line count refuses

- **WHEN** a client passes `lines` 0 to a read-window tool
- **THEN** the result carries status `invalid_chunk` naming the line count

#### Scenario: A range without a start line refuses

- **WHEN** a client passes `mode` range without `start_line`
- **THEN** the result carries status `invalid_chunk` stating that the range mode requires the 1-based start line

#### Scenario: A start line outside the range mode refuses

- **WHEN** a client passes `start_line` with a mode other than range
- **THEN** the result carries status `invalid_chunk` stating that `start_line` belongs to the range mode only

#### Scenario: A zero start line refuses

- **WHEN** a client passes `start_line` 0 in range mode
- **THEN** the result carries status `invalid_chunk` stating the 1-based bound