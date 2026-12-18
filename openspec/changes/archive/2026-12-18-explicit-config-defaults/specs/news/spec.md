# Spec Delta

## MODIFIED Requirements

### Requirement: read_news selects the item's language

The `read_news` language parameter SHALL select the item's language file, defaulting to the configured language — English in the shipped configuration. When the requested language file is absent, the English file SHALL be served and the fallback reported. A language tag that is not a single path component — empty, containing `/`, or beginning with `.` — SHALL be reported as `invalid_language` with a reason, never resolved against the filesystem.

#### Scenario: The requested language is missing

- **WHEN** a client requests a language the item does not ship
- **THEN** the English text is served and the fallback is reported

#### Scenario: A traversal-shaped language tag

- **WHEN** a client requests a language containing a path separator or a leading dot
- **THEN** the result reports `invalid_language` with a reason