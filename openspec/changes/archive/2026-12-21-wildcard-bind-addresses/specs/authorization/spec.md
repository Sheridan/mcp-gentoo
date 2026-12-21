# Spec Delta

## MODIFIED Requirements

### Requirement: Only requests addressed to the local machine are accepted

For specific-address binds the server SHALL accept a request only when its `Host` header addresses the configured bind address or a loopback address and, when an `Origin` header is present, that header matches the same addresses; a request addressed to any other host SHALL be refused before MCP processing begins. For `all`, `0.0.0.0`, `::`, and interface-name binds the server performs no Host/Origin validation — the bearer-credential gate is the sole access control.

#### Scenario: Host header names a foreign host

- **GIVEN** the service is configured with a specific-address `server.host`
- **WHEN** a request presenting a valid credential arrives with a `Host` header naming a host that is neither the configured bind address nor a loopback address
- **THEN** the server refuses it with `421 Misdirected Request`
- **AND** no MCP processing occurs

#### Scenario: Origin header names a foreign origin

- **GIVEN** the service is configured with a specific-address `server.host`
- **WHEN** a request presenting a valid credential arrives whose `Origin` header does not match the configured bind address or a loopback address
- **THEN** the server refuses it with `403 Forbidden`
- **AND** no MCP processing occurs

#### Scenario: Host and Origin are both local

- **WHEN** a request arrives with a `Host` header addressing the configured bind address or a loopback address and a matching `Origin` header
- **THEN** the server processes it through normal authentication

#### Scenario: Host addresses the configured non-loopback bind address

- **WHEN** the service is configured with a specific non-loopback `server.host` and a request presenting a valid credential arrives with a `Host` header addressing that address
- **THEN** the server processes it through normal authentication

#### Scenario: A non-specific bind does not filter Host or Origin

- **GIVEN** the service is configured with `server.host` set to `all`, `0.0.0.0`, `::`, or an interface name
- **WHEN** a request presenting a valid credential arrives with a `Host` header naming a foreign host
- **THEN** the server processes it through normal authentication
- **AND** no `421` or `403` refusal based on the `Host` or `Origin` header occurs

#### Scenario: A non-specific bind still requires a credential

- **GIVEN** the service is configured with `server.host` set to `all`, `0.0.0.0`, `::`, or an interface name
- **WHEN** a request arrives with a `Host` header naming a foreign host and no bearer credential
- **THEN** the server answers `401 Unauthorized`
- **AND** no tool handler is invoked

### Requirement: The service listens on the configured address

The deployed service SHALL bind at startup the address or address selection `server.host` configures. The default and the shipped example configuration SHALL remain loopback. A non-loopback bind is reachable from other machines subject to the bearer-credential gate — and, for specific-address binds only, to the Host/Origin filter. Protecting the exposed address:port combination beyond those gates is the administrator's responsibility.

#### Scenario: Service startup with the default loopback host

- **WHEN** the service starts with a loopback `server.host`
- **THEN** the listening socket addresses a loopback address only

#### Scenario: Service startup with a non-loopback interface address

- **WHEN** the service starts with `server.host` set to a specific non-loopback address of the machine
- **THEN** the service listens on that address and port
- **AND** a client on another machine reaches the API by presenting the configured credential and a `Host` header addressing that address

#### Scenario: Service startup with all

- **WHEN** the service starts with `server.host` set to `all`
- **THEN** the service listens on every address the machine has, IPv4 and IPv6
- **AND** a client reaches the API through any of the machine's addresses presenting the configured credential

#### Scenario: Service startup with the IPv4 wildcard

- **WHEN** the service starts with `server.host` set to `0.0.0.0`
- **THEN** the service listens on every IPv4 address of the machine
- **AND** the service listens on no IPv6 address

#### Scenario: Service startup with the IPv6 wildcard

- **WHEN** the service starts with `server.host` set to `::`
- **THEN** the service listens on every IPv6 address of the machine
- **AND** the service listens on no IPv4 address

#### Scenario: Service startup with an interface name

- **WHEN** the service starts with `server.host` set to the name of an interface the machine has
- **THEN** the service listens on that interface's addresses and the configured port
- **AND** the bound IPv6 addresses are global unicast, Unique Local, or loopback addresses only — a link-local address is never bound

## ADDED Requirements

### Requirement: The configuration loader accepts the bind vocabulary

The configuration loader SHALL accept as `server.host` any of: `localhost`; a specific unicast IP address (IPv4 or IPv6, loopback or non-loopback); `all`; `0.0.0.0`; `::`; or the name of a network interface the machine has. IPv6 scope ids, hostnames other than `localhost` that are not names of the machine's interfaces, and non-string values SHALL be refused: startup SHALL fail naming the key and the server SHALL NOT listen on any address in that case.

#### Scenario: IPv4 wildcard configured

- **WHEN** the configuration sets `server.host` to `0.0.0.0`
- **THEN** the loader accepts it and startup proceeds

#### Scenario: IPv6 wildcard configured

- **WHEN** the configuration sets `server.host` to `::`
- **THEN** the loader accepts it and startup proceeds

#### Scenario: all configured

- **WHEN** the configuration sets `server.host` to `all`
- **THEN** the loader accepts it and startup proceeds

#### Scenario: Existing interface name configured

- **WHEN** the configuration sets `server.host` to the name of an interface the machine has
- **THEN** the loader accepts it and startup proceeds

#### Scenario: Unknown interface name configured

- **WHEN** the configuration sets `server.host` to a name that is neither a magic word, an address, nor an interface of the machine
- **THEN** startup fails naming the key
- **AND** the server listens on no address

#### Scenario: Scope id configured

- **WHEN** the configuration sets `server.host` to a loopback address carrying an IPv6 scope id such as `::1%lo`
- **THEN** startup fails naming the key

#### Scenario: Hostname other than localhost configured

- **WHEN** the configuration sets `server.host` to a hostname that is not `localhost` and not an interface of the machine
- **THEN** startup fails naming the key

#### Scenario: Specific non-loopback address configured

- **WHEN** the configuration sets `server.host` to a specific non-loopback unicast address of the machine
- **THEN** the loader accepts it and startup proceeds

## REMOVED Requirements

### Requirement: Only specific bind addresses are accepted

**Reason**: Replaced by the widened bind vocabulary: `all`, `0.0.0.0`, `::`, and existing interface names are now accepted by the configuration loader (see *The configuration loader accepts the bind vocabulary*). The wildcard refusal this requirement encoded was ADR 0037's mitigation for the missing derivable Host/Origin allowlist; that decision is superseded — non-specific binds run without the Host/Origin filter, guarded by the bearer-credential gate alone.

**Migration**: No action for existing deployments — every value the old requirement accepted (`localhost` and specific IPv4/IPv6 addresses) remains accepted and behaves identically. Administrators who pinned a specific literal because they wanted a wider surface can now write `all`, `0.0.0.0`, `::`, or an interface name; the exposed surface widens with the choice, and protecting it beyond the credential gate remains the administrator's job.