# Spec Delta

## MODIFIED Requirements

### Requirement: Only requests addressed to the local machine are accepted

The server SHALL accept a request only when its `Host` header addresses the configured bind address or a loopback address and, when an `Origin` header is present, that header matches the same addresses. A request addressed to any other host SHALL be refused before MCP processing begins.

#### Scenario: Host header names a foreign host

- **WHEN** a request presenting a valid credential arrives with a `Host` header naming a host that is neither the configured bind address nor a loopback address
- **THEN** the server refuses it with `421 Misdirected Request`
- **AND** no MCP processing occurs

#### Scenario: Origin header names a foreign origin

- **WHEN** a request presenting a valid credential arrives whose `Origin` header does not match the configured bind address or a loopback address
- **THEN** the server refuses it with `403 Forbidden`
- **AND** no MCP processing occurs

#### Scenario: Host and Origin are both local

- **WHEN** a request arrives with a `Host` header addressing the configured bind address or a loopback address and a matching `Origin` header
- **THEN** the server processes it through normal authentication

#### Scenario: Host addresses the configured non-loopback bind address

- **WHEN** the service is configured with a non-loopback `server.host` and a request presenting a valid credential arrives with a `Host` header addressing that address
- **THEN** the server processes it through normal authentication

## ADDED Requirements

### Requirement: The service listens on the configured address

The deployed service SHALL bind the address configured in `server.host` at startup. The default and the shipped example configuration SHALL remain loopback. When the administrator configures a non-loopback address, the service SHALL be reachable from other machines subject to the Host/Origin filter and the bearer-token gate; protecting the exposed address:port combination beyond those gates is the administrator's responsibility.

#### Scenario: Service startup with the default loopback host

- **WHEN** the service starts with a loopback `server.host`
- **THEN** the listening socket addresses a loopback address only

#### Scenario: Service startup with a non-loopback interface address

- **WHEN** the service starts with `server.host` set to a specific non-loopback address of the machine
- **THEN** the service listens on that address and port
- **AND** a client on another machine reaches the API by presenting the configured credential and a `Host` header addressing that address

### Requirement: Only specific bind addresses are accepted

The configuration loader SHALL accept as `server.host` the value `localhost` or a specific unicast IP address (IPv4 or IPv6, loopback or non-loopback). Wildcard addresses, IPv6 scope ids, hostnames other than `localhost`, and non-string values SHALL be refused: startup SHALL fail naming the key and the server SHALL NOT listen on any address in that case.

#### Scenario: Wildcard address configured

- **WHEN** the configuration sets `server.host` to a wildcard address such as `0.0.0.0` or `::`
- **THEN** startup fails naming the key
- **AND** the server listens on no address

#### Scenario: Scope id configured

- **WHEN** the configuration sets `server.host` to a loopback address carrying an IPv6 scope id such as `::1%lo`
- **THEN** startup fails naming the key

#### Scenario: Hostname other than localhost configured

- **WHEN** the configuration sets `server.host` to a hostname other than `localhost`
- **THEN** startup fails naming the key

#### Scenario: Specific non-loopback address configured

- **WHEN** the configuration sets `server.host` to a specific non-loopback unicast address of the machine
- **THEN** the loader accepts it and startup proceeds

## REMOVED Requirements

### Requirement: The service is reachable only over loopback

**Reason**: Replaced by the administrator-chosen bind address: the service listens on whatever specific address `server.host` configures, and protecting the exposed address:port combination beyond the Host/Origin filter and the bearer-token gate is the administrator's responsibility. Wildcard binds remain refused under the new requirements.

**Migration**: No action for loopback deployments — loopback remains the default and the shipped example value, and their behavior is unchanged. Administrators wanting reachability from other machines set `server.host` to a specific interface address; the Host/Origin filter and the token gate keep working as before.