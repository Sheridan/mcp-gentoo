# Spec Delta

## MODIFIED Requirements

### Requirement: Responses state whether content was cached

Every successful text response SHALL report whether the content was served
from cache or freshly fetched, together with the fetch timestamp as an
ISO-8601 value in the host's local time zone, rendered with its UTC offset.

#### Scenario: Cache hit

- **WHEN** the same URL is fetched twice within the cache TTL
- **THEN** the second response reports cached content and the server makes no second network request