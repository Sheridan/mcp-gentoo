# Spec Delta

## ADDED Requirements

### Requirement: Malformed edit payloads are refused

The edit tool SHALL refuse a payload that carries both or neither of `content` and `replacements`, or a replacement that is not an object with exactly the string keys `old` and `new`, with `invalid_payload` and a readable reason, without writing.

#### Scenario: An ambiguous payload refuses

- **WHEN** an edit carries both `content` and `replacements`, or neither
- **THEN** the tool reports `invalid_payload` stating that exactly one is required, and the file is unchanged

#### Scenario: A malformed replacement refuses

- **WHEN** an edit carries a replacement that is not an object with exactly the string keys `old` and `new`
- **THEN** the tool reports `invalid_payload` naming the malformed element, and the file is unchanged

### Requirement: An unknown create kind is refused

The create tool SHALL refuse a `kind` outside `file` and `directory` with `invalid_kind` and a reason naming the accepted kinds, creating nothing.

#### Scenario: An unknown kind refuses

- **WHEN** the create tool is called with a `kind` outside `file` and `directory`
- **THEN** the tool reports `invalid_kind` naming the accepted kinds, and nothing is created

### Requirement: A chown naming neither owner nor group is refused

The chown tool SHALL refuse a call naming neither an owner nor a group with `invalid_owner` and a reason stating that an owner and/or a group is required, changing nothing.

#### Scenario: A chown without a target identity refuses

- **WHEN** the chown tool is called with neither an owner nor a group
- **THEN** the tool reports `invalid_owner` stating that an owner and/or a group is required, and the ownership is unchanged

## MODIFIED Requirements

### Requirement: Failures carry a classified status and a reason

Every failed operation SHALL return a status from the filesystem set —
`protected_path`, `not_found`, `target_exists`, `not_empty_directory`,
`not_a_directory`, `is_binary`, `invalid_encoding`, `invalid_pattern`,
`invalid_path`, `invalid_owner`, `invalid_mode`, `invalid_kind`,
`invalid_payload`, `special_file`, `read_timeout`, `file_too_large`,
`no_match`, `ambiguous_match`, `read_only_fs`, `permission_denied`,
`io_error` — or the shared `sync_in_progress` or `invalid_chunk` — with a
human- and LLM-readable reason.

#### Scenario: An operation fails

- **WHEN** any tool call fails
- **THEN** the result carries a status from the filesystem set and a readable reason