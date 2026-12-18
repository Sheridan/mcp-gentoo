# Spec Delta

## MODIFIED Requirements

### Requirement: The server reads file content in full, by head and tail lines, or by middle range

The read tool SHALL return a file's entire content, its first or last N lines (head and tail, configured default 20), or a middle range starting at a 1-based line for N lines, reporting the lines returned, their positions, and whether content exists beyond them. A read above the documented size limit SHALL report `file_too_large` with the size; a range start beyond the scan cap reports the same status with the reason. Binary SHALL report `is_binary`; non-UTF-8 SHALL report `invalid_encoding`.

#### Scenario: A small text file is read in full

- **WHEN** the read tool is called in full mode on a small text file
- **THEN** the entire content is returned

#### Scenario: The head of a file is read

- **WHEN** the read tool is called in head mode with N lines
- **THEN** the first N lines are returned with a flag saying whether more exists

#### Scenario: A middle range of a file is read

- **WHEN** the read tool is called in range mode with a start line and N lines
- **THEN** the N lines starting at that line are returned with their positions and flags saying whether content exists before and after them

#### Scenario: A range starts past the end of the file

- **WHEN** the range's start line is beyond the file's last line
- **THEN** the tool returns zero lines with a note carrying the file's line count

#### Scenario: A range starts beyond the scan cap

- **WHEN** the range start lies beyond the documented scan cap of a huge file
- **THEN** the tool reports `file_too_large` with the reason

#### Scenario: A binary file is read

- **WHEN** the read tool is called on a file whose first chunk carries NUL bytes
- **THEN** the tool reports `is_binary` with a reason

#### Scenario: A huge file is read in full

- **WHEN** a full read is requested for a file above the documented size limit
- **THEN** the tool reports `file_too_large` with the file's size

#### Scenario: A blocking pseudo-file is read

- **WHEN** the read tool is called on a path under `/proc` that blocks on read
- **THEN** the tool reports `read_timeout` with a reason

#### Scenario: A line exceeds the per-line cap

- **WHEN** the read tool returns a line longer than the documented per-line cap
- **THEN** the line comes back truncated with an explicit flag