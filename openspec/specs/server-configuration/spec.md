# server-configuration Specification

## Purpose

Governs the configuration file as the single source of the server's settings: the strict loader that refuses to start on a missing or unsupported section or key, the unit-suffix value notation for byte and time settings, and the obligation that every supported key is explicit and documented in the shipped example configuration.

## Requirements

### Requirement: The configuration file is the single source of server settings

The server SHALL read every file-configurable setting from the configuration file at startup. A missing section or key SHALL fail startup naming it, and an unsupported section or key SHALL fail startup likewise. No code default SHALL be substituted for an absent setting; the bootstrap log level, the configuration file's own path, the built-in protection minimum, and the documented environment seams exist outside the file by design.

#### Scenario: A complete file starts the server

- **GIVEN** a configuration file carrying every supported section and key
- **WHEN** the server starts
- **THEN** the server starts and serves the configured values

#### Scenario: A missing key refuses startup

- **GIVEN** a configuration file carrying every section but one key of `[fetch]`
- **WHEN** the server starts
- **THEN** startup fails with an error naming the section and the missing key, and no socket opens

#### Scenario: An unsupported key refuses startup

- **GIVEN** a configuration file carrying a key the server does not support
- **WHEN** the server starts
- **THEN** startup fails with an error naming the key

### Requirement: Byte and time values accept unit suffixes

A byte-count setting SHALL accept a plain integer (bytes) or a string carrying the case-sensitive suffix `k`, `M`, `G`, or `T` (1024-based). A time setting SHALL accept a plain integer (seconds) or a string carrying the suffix `s`, `m`, `h`, `d`, `w`, or `y` (w = 7 days, y = 365 days). A counter setting SHALL accept a plain integer only. A wrong-family suffix, an unknown suffix, or a wrong case SHALL fail startup naming the key.

#### Scenario: A suffixed byte value normalizes to bytes

- **GIVEN** a configuration file carrying `"8M"` for a byte-count key
- **WHEN** the configuration loads
- **THEN** the served value is 8388608 bytes

#### Scenario: A plain integer stays in the key's canonical unit

- **GIVEN** a configuration file carrying `15` for a time key
- **WHEN** the configuration loads
- **THEN** the served value is 15 seconds

#### Scenario: A wrong-family suffix refuses startup

- **GIVEN** a configuration file carrying `"8M"` for a time key
- **WHEN** the configuration loads
- **THEN** startup fails with an error naming the key

#### Scenario: An unknown suffix refuses startup

- **GIVEN** a configuration file carrying `"5MB"` for a byte-count key
- **WHEN** the configuration loads
- **THEN** startup fails with an error naming the key

### Requirement: The shipped configuration documents every supported key

The committed example configuration SHALL carry every supported section and key explicitly — uncommented, with its value — and every key SHALL carry a comment stating what it controls, its unit, and its accepted range. The example SHALL pass the strict loader, which pins the example's key set to the loader's supported set in both directions.

#### Scenario: The committed example passes the strict loader

- **WHEN** the committed example configuration is loaded
- **THEN** it loads without error — every supported section and key is present

#### Scenario: A key missing from the example is refused

- **GIVEN** a loader supporting a key the example configuration does not carry
- **WHEN** the example configuration is loaded
- **THEN** startup fails naming the missing key
