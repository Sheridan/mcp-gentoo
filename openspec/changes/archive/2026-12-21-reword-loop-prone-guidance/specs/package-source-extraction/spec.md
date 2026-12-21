# Spec Delta

## MODIFIED Requirements

### Requirement: Every successful extraction reports the cleanup obligation

Every response for a successfully extracted distfile SHALL carry a cleanup
hint: the absolute path, its size, its file count, and the instruction that
when the caller reports the extraction results it should ask the user for
permission and remove the directory with the delete tool (recursively). The
hint SHALL state that the scratch root is under `/tmp`, is also cleared on
reboot, and that leaving the directories in place is harmless.

#### Scenario: Cleanup hint present

- **WHEN** an extraction succeeds
- **THEN** the response contains the path, size, file count, and the
  deletion instruction naming the delete tool, anchored to reporting the
  results and stating that leaving the directories is harmless