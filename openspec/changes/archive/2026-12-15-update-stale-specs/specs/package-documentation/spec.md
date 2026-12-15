# Spec Delta

## MODIFIED Requirements

### Requirement: The map reports tree metadata and upstream pointers

The map SHALL report the package's homepage, the upstream URLs derivable
from the metadata.xml `<upstream><remote-id>` entries of known types
(github, gitlab, sourceforge), and a pointer to that file itself.
Remote-ids of unknown types SHALL be reported verbatim, not dropped. The map
SHALL NOT inline document text: long descriptions are reachable through the
metadata pointer, not embedded in the result. Maintainer e-mail addresses MAY
appear in a source entry's detail as configuration metadata.

#### Scenario: remote-id yields an upstream URL

- **WHEN** the package's metadata.xml declares a github remote-id
- **THEN** the map lists the derived github URL among its upstream sources

#### Scenario: Unknown remote-id type

- **WHEN** metadata.xml carries a remote-id type the tool does not map
- **THEN** the entry is reported verbatim with its type, not dropped