# authorization Specification

## Purpose

Controls who may reach the mcp-gentoo HTTP API and what an authenticated caller is permitted to do. The service
can install and remove packages as root, so its API is closed to every caller that does not present a valid
credential, and to requests that are not directed at the local machine.

## Requirements

### Requirement: Unauthenticated requests are rejected before any side effect

The server SHALL reject every MCP request that does not present a valid bearer credential. Rejection SHALL
occur before any tool logic runs and before any package-management operation is attempted, so that an
unauthenticated caller cannot cause any change on the host.

#### Scenario: Request carries no credential

- **WHEN** a client sends an MCP request with no `Authorization` header
- **THEN** the server answers `401 Unauthorized`
- **AND** no tool handler is invoked
- **AND** no package-management operation is attempted

#### Scenario: Request carries an unrecognized credential

- **WHEN** a client sends an MCP request whose bearer token the server does not recognise
- **THEN** the server answers `401 Unauthorized`
- **AND** no tool handler is invoked

### Requirement: A valid credential grants the entire API

A request presenting a valid credential SHALL be granted access to the whole API. Access SHALL NOT be
partitioned by scope or by operation class: one credential is sufficient for read operations and for write
operations alike.

#### Scenario: Authenticated read operation

- **WHEN** an authenticated client invokes a read-only operation
- **THEN** the server executes it and returns the result

#### Scenario: Authenticated write operation

- **WHEN** an authenticated client invokes an operation that changes package state
- **THEN** the server executes it without any additional credential, scope, or confirmation step

### Requirement: Only requests addressed to the local machine are accepted

For specific-address binds the server SHALL accept a request only when its `Host` header addresses the configured
bind address or a loopback address and, when an `Origin` header is present, that header matches the same addresses;
a request addressed to any other host SHALL be refused before MCP processing begins. For `all`, `0.0.0.0`, `::`, and
interface-name binds the server performs no Host/Origin validation — the bearer-credential gate is the sole access
control.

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

The deployed service SHALL bind at startup the address or address selection `server.host` configures. The default
and the shipped example configuration SHALL remain loopback. A non-loopback bind is reachable from other machines
subject to the bearer-credential gate — and, for specific-address binds only, to the Host/Origin filter. Protecting
the exposed address:port combination beyond those gates is the administrator's responsibility.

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

### Requirement: The configuration loader accepts the bind vocabulary

The configuration loader SHALL accept as `server.host` any of: `localhost`; a specific unicast IP address (IPv4 or
IPv6, loopback or non-loopback); `all`; `0.0.0.0`; `::`; or the name of a network interface the machine has. IPv6
scope ids, hostnames other than `localhost` that are not names of the machine's interfaces, and non-string values
SHALL be refused: startup SHALL fail naming the key and the server SHALL NOT listen on any address in that case.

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

### Requirement: Credentials are kept out of the repository

The deployed service SHALL obtain its credential from a configuration file located outside the repository. No
credential value SHALL be committed to the repository, and the development configuration SHALL contain only an
obviously non-secret placeholder.

#### Scenario: Repository is searched for credentials

- **WHEN** the committed tree is searched for the deployed credential value
- **THEN** no match is found

#### Scenario: Development configuration is inspected

- **WHEN** the committed development configuration is read
- **THEN** its credential field holds an obvious placeholder rather than a real secret

### Requirement: The server fails to start without a configured credential

The server SHALL NOT substitute a default credential when none is configured. Startup SHALL fail when the
credential is missing or empty, and the server SHALL NOT listen on any address in that case.

#### Scenario: Server starts with an empty credential

- **WHEN** the server starts and its configuration carries an empty credential
- **THEN** startup fails
- **AND** the server does not listen on any address

#### Scenario: Deployed configuration file is missing

- **WHEN** the deployed service starts and its configuration file does not exist
- **THEN** startup fails rather than serving an unauthenticated API

### Requirement: The health endpoint discloses nothing

The service SHALL expose a health endpoint that does not require a credential and that discloses no information
about the host, the filesystem, the package-manager configuration, or the installed packages.

#### Scenario: Health endpoint is called without a credential

- **WHEN** a client requests the health endpoint without a credential
- **THEN** the server answers with a success status

#### Scenario: Health response is inspected

- **WHEN** the health response body is examined
- **THEN** it contains no filesystem paths, version details, repository contents, or package listings

### Requirement: Authentication failures are logged without the credential

The service SHALL record authentication rejections in its log with enough detail to diagnose them, and SHALL NOT
record the credential value itself.

#### Scenario: A rejected request is logged

- **WHEN** a request is rejected for a missing or invalid credential
- **THEN** a log entry records the rejection and its cause

#### Scenario: Log entries are searched for the credential

- **WHEN** the log is searched for the configured credential value
- **THEN** no match is found