# Spec Delta

## MODIFIED Requirements

### Requirement: Text is delivered in full, head, tail, and range modes

The tool SHALL deliver text in the same modes the read tool defines — `full`, `head` (first N lines, defaulting to the server-configured count — 20 in the shipped configuration), `tail` (last N lines), and `range` (1-based `start_line` plus `lines`) — reporting the lines returned, their positions, whether more content exists beyond them, and per-line truncation, with the same caps and flags as the read tool's contract.

#### Scenario: Head mode

- **WHEN** the tool is called with `mode=head` and `lines=5` on a page of 100 lines
- **THEN** the response contains the first 5 lines with `lines_returned=5` and `more_exists=true`

#### Scenario: Range mode

- **WHEN** the tool is called with `mode=range`, `start_line=10`, and `lines=10`
- **THEN** the response contains lines 10–19 with their positions and beyond-flags