# Spec Delta

## MODIFIED Requirements

### Requirement: The reader delivers text in the read tool's modes

The reader SHALL deliver content in the same modes the read tool defines — `full`, `head` (defaulting to the server-configured line count — 20 in the shipped configuration), `tail`, and `range` (1-based `start_line` plus `lines`) — with the same position fields, beyond-flags, per-line truncation, and size caps as the read tool's contract. Content that is binary after decompression SHALL be reported with a binary status; content that cannot be decoded SHALL be reported with an encoding status.

#### Scenario: Range read of a large changelog

- **WHEN** the reader is called with `mode=range`, `start_line=100`, `lines=50` on a large decompressed ChangeLog
- **THEN** the response contains exactly those lines with positions and beyond-flags

#### Scenario: Binary content after decompression

- **WHEN** a decompressed file's content is not decodable text
- **THEN** the response reports the binary status without content