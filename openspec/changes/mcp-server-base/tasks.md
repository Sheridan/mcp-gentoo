# Tasks

## 1. Configuration and credential

- [x] 1.1 Add configuration loading from a TOML file with the keys `server.host`, `server.port`, and
  `server.token`, and nothing else. The production path is `/etc/portage/mcp-gentoo.toml`, the development path
  is `deployment/config.example.toml`. Transport security is not configurable. Verify: `make typecheck`
  passes, and a unit test covers a missing file, an empty credential, and a fully populated file.
- [x] 1.2 Make startup fail loudly when the configuration file or its credential is missing or empty, and make
  the server not listen in that case. Verify: a unit test confirms both failure modes, and an integration test
  confirms no socket is opened.
- [x] 1.3 Add `deployment/config.example.toml` documenting every configuration key with development values and
  an obviously non-secret placeholder credential. Verify: `make doc` renders it, and the placeholder is not a
  plausible real secret.
- [x] 1.4 Document the production configuration path, the placeholder replacement requirement, and credential
  rotation in `docs/`. Verify: `make doc` builds and the page states that the placeholder must be replaced
  before deploying.

## 2. Token verification

- [x] 2.1 Implement a token verifier that compares the presented bearer token to the configured credential
  using a constant-time comparison. Verify: unit tests cover matching, non-matching, empty, and missing tokens.
- [x] 2.2 Ensure the verifier never logs or returns the credential value. Verify: a unit test asserts that no
  verifier code path exposes the credential in a return value or log record.
- [x] 2.3 Wire the verifier and the auth settings together in server construction, since the SDK rejects a
  configuration where only one is supplied. Verify: a unit test confirms that constructing the server with only
  one of the two raises, and that supplying both succeeds.

## 3. Transport security and binding

- [x] 3.1 Configure the server to bind to a loopback address explicitly rather than a wildcard. Verify: an
  integration test confirms the listening socket is loopback-only.
- [x] 3.2 Keep DNS-rebinding protection enabled and pin the accepted host and origin values in code rather
  than in configuration. Verify: an integration test rejects a request whose `Host` names a foreign hostname
  and one whose `Origin` does not match.
- [x] 3.3 Set the token-resource validation flag explicitly so no deprecation warning is emitted at startup.
  Verify: starting the server produces no warning on stderr.

## 4. Server and health endpoint

- [x] 4.1 Construct the MCP server over Streamable HTTP with the logging foundation from
  `add-project-foundation`, so all output goes to stderr. Verify: an integration test confirms the server
  starts and that nothing is written to stdout during startup or request handling.
- [x] 4.2 Add the health route returning a bare success status. Verify: an integration test confirms it answers
  without a credential and that its body contains no paths, versions, or package data.
- [x] 4.3 Add an integration test asserting that a request with no credential is rejected before any tool
  handler runs, and that no package operation is attempted. Verify: the test fails if the verifier is removed
  from the configuration.

## 5. Development workflow

- [x] 5.1 Add a `make run` target that starts the server in the foreground using
  `deployment/config.example.toml` read as-is, with no generation step and no gitignored copy. Verify:
  `make run` starts the server and it listens on loopback port `1337`.
- [x] 5.2 Verify `make run` requires no server-side credential fallback. Verify: an integration test confirms
  the server refuses to start when the configuration carries an empty credential.
- [x] 5.3 Confirm `make clean` does not touch `deployment/`. Verify: after `make clean` the example
  configuration is unchanged and still tracked.

## 6. systemd service

- [x] 6.1 Author the systemd unit at `deployment/gentoo/files/mcp-gentoo.service`, running as root and
  carrying no credential and no `EnvironmentFile=`. Verify: `systemd-analyze verify` accepts the unit, and the
  unit file contains no credential value.
- [x] 6.2 Add sandboxing directives restricting the filesystem to the Portage state, cache, and configuration
  directories. Verify: the service starts and a Portage read operation succeeds under the sandbox.
- [x] 6.3 Document that installing and enabling the unit is the administrator's action, performed through the
  ebuild rather than by any target in this repository. Verify: the docs name the supported path and the
  project ships no automation that writes to `/etc/systemd/system/`.
- [x] 6.4 Document that the deployed configuration at `/etc/portage/mcp-gentoo.toml` is created by the
  administrator and should be owned by root. Verify: the docs state the path, the ownership, and that the
  service fails to start when the file is absent.
- [x] 6.5 Verify the log records an authentication rejection without containing the credential. Verify:
  triggering a rejection produces a log entry, and searching the log for the credential finds nothing.
- [x] 6.6 If a reverse-proxy configuration is shipped under `deployment/`, verify it preserves the `Host`
  header and that the docs state a real hostname must be named in the transport security settings. Verify:
  reading the shipped configuration and the docs, an administrator can see the requirement without hitting a
  `421` first.

## 7. Documentation

- [x] 7.1 Document the access model in `docs/`, including the explicit statement that a valid credential grants
  the full API with no scope partitioning and no interlock on destructive operations. Verify: `make doc` builds
  and the page states the accepted risk rather than omitting it.
- [x] 7.2 Write an ADR recording the static-token decision, the rejection of scopes, and the root-service
  decision with its sandboxing rationale. Verify: the ADR is short, numbered, in English, and rendered by
  `make doc`.
- [x] 7.3 Record in `docs/` why stdio was rejected as a transport for this service, including the fact that the
  SDK's authorization does not apply over stdio at all. Verify: the page explains the reasoning, not just the
  outcome.

## Workflow follow-up

- Resolve the two open questions in `design.md` (rotation procedure, possibility of a second credential)
  before archiving.
- Archive the change once the integration tests pass against a real server.
- Verify the archived result with `openspec list --specs` and `openspec show authorization --type spec`.