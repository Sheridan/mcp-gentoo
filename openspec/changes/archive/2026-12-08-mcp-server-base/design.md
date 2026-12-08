# Design

## Context

See `proposal.md` — Why, and `add-project-foundation` for the toolchain, layout, and logging conventions this
builds on.

Constraints established by the SDK and the host, verified rather than assumed:

- The `mcp` SDK 2.3.0 implements the OAuth 2.1 **resource-server** half natively. A server supplies a token
  verifier and an `AuthSettings`; the SDK performs verification, publishes protected-resource metadata, and
  answers unauthenticated requests itself.
- `token_verifier=` and `auth=` must be passed together. Supplying one without the other raises `ValueError`
  before the server serves a request.
- Authorization is an HTTP concern only. It does not apply to stdio or to an in-memory test client, which is
  one more reason this change commits to Streamable HTTP.
- With no transport-security configuration, the app enables DNS-rebinding protection and accepts only requests
  whose `Host` addresses localhost, with a matching `Origin` when one is present. **The secure posture is the
  default**; configuring it wrongly is how it gets lost.
- The SDK ships no `workers=`, no health route, and no production settings object. Those are the operator's.
- `AuthSettings.required_scopes` is optional and defaults to `None`, so a scope-less configuration is
  supported rather than worked around.
- Leaving `validate_token_resource` unset while `resource_server_url` is set emits an `MCPDeprecationWarning`.
  That warning is a `UserWarning` and is printed, so it must be silenced deliberately rather than ignored.
- Protocol revision 2026-07-28 removes the handshake and the session, so authentication is inherently
  per-request. There is no session to authenticate, which suits a single-worker daemon.
- The service runs as root because Portage requires it.

## Goals / Non-Goals

**Goals:**

- A server that refuses every request lacking a valid credential, before any tool logic runs.
- A configuration in which the secure defaults stay secure — the loopback bind and the host allowlist are
  pinned explicitly rather than inherited by accident.
- A credential that never appears in the repository, in the service definition, or in the log.
- Integration tests that exercise the real authentication path, including the rejection cases, since a
  security boundary that is only unit-tested is not verified.

**Non-Goals:**

- Issuing tokens, running a login page, or hosting an authorization server. The SDK is explicit that new
  servers should not embed one.
- Scope-based or per-operation access control.
- Any confirmation step, rate limit, or interlock on destructive operations.
- TLS termination, and any decision about whether a reverse proxy sits in front of the service. That is the
  administrator's call; the project ships correct artifacts and documents the constraint that a real hostname
  must be named in the transport security settings. See `add-project-foundation` design decision 9.
- Multi-worker or multi-replica deployment, and the `requestState` key sharing that would require.

## Decisions

### 1. Static bearer token, verified against a configured value

The server holds the expected credential and compares each request's bearer token to it. Constant-time
comparison, so a partial match cannot be probed by timing.

*Alternatives considered:* **JWT with signature verification** — requires an issuer, key distribution, and
expiry handling, all of which solve problems a single trusted client does not have. **Full OAuth 2.1
authorization server** — the SDK supports embedding one but explicitly advises against it for new servers.
**mTLS** — disproportionate for a loopback service.

*Consequence:* there is no expiry and no revocation except by replacing the credential and restarting. That is
recorded as an accepted risk rather than solved.

### 2. No scopes; `required_scopes` left unset

One credential, one trusted client, full API. Partitioning access would add configuration and failure modes
with no caller to benefit from them.

*Alternatives considered:* **scopes per operation class** — rejected by the operator: a token that is valid at
all is valid for everything Portage can do, and partial access would create the illusion of a boundary that
root privileges do not actually provide.

### 3. Transport security pinned in code, not configurable

The loopback bind and the accepted host and origin values are stated in code. They are deliberately **not**
configuration keys.

The reason is that the secure posture is the default and should not be something an operator can weaken by
editing a file without thinking about it. An administrator who binds to an external interface, or places the
service behind a reverse proxy, is making a deliberate deployment decision; the resulting change to request
filtering follows from that decision and is theirs to reason about.

`validate_token_resource` is set explicitly to avoid the deprecation warning, which would otherwise be printed
on every startup.

*Alternative considered:* **exposing `allowed_hosts` and `allowed_origins` as configuration** — rejected. It
would make the reverse-proxy case marginally more convenient while turning a security control into a config
flag, for a deployment that is single-operator on one machine.

### 4. The credential lives in the configuration file, not in the environment

A single configuration file is the sole source of both settings and credential. In production it is
`/etc/portage/mcp-gentoo.toml`, created by the administrator. In development the same file shape is used, read
directly from the committed example.

`EnvironmentFile=` is not used. There is no second channel for the credential, which removes a whole class of
misconfiguration where the unit file and the configuration file disagree.

The systemd unit therefore contains no credential and references no credential file. Its only job is to run
the server, which reads its own configuration.

*Alternative considered:* **`EnvironmentFile=` at mode `0600`** — rejected in favour of one configuration
source. The original motivation was to keep the credential out of a world-readable unit file, and that is
still satisfied: the unit file holds no credential at all.

### 5. Development uses the committed example configuration directly

`make run` reads `deployment/config.example.toml` as-is. There is no generated `.dev-token`, no first-run
generation, and no gitignored copy.

The example carries an obviously non-secret placeholder credential. It is not a secret and is not meant to be
one: the development server binds to loopback on a developer machine, where anyone who could abuse the token
could already read the configuration.

The protection against the example reaching production is structural rather than mechanical. The deployed
service reads `/etc/portage/mcp-gentoo.toml`, a different path, and fails to start when that file is absent.
An administrator who copies the example across and leaves the placeholder in place has made a deliberate
choice, and the documentation says so plainly.

*Alternatives considered:* **generating a token on first run into a gitignored file** — dropped; a generated
value in a development configuration adds a step and a file without adding protection on loopback. **A
gitignored copy of the example** — rejected as an extra mechanism for the same non-goal. **Refusing to start
when the credential equals the placeholder** — rejected because it would break `make run` unless an explicit
development escape hatch were added, which costs more than the risk it retires.

### 6. Root service, sandboxed everywhere except Portage access

The service runs as root because Portage requires it. Everything else is constrained by systemd directives —
`ProtectSystem=strict`, an explicit `ReadWritePaths` set covering only the Portage state and cache directories,
`PrivateTmp`, and a reduced capability bounding set.

This does not make the process unprivileged, and it would be misleading to claim otherwise. What it does is
limit the blast radius of a compromised dependency: the HTTP stack gains root, but root with a filesystem view
restricted to the directories Portage actually needs.

*Alternative considered:* **non-root service with a narrow sudoers rule for write operations** — better
isolation in principle, but it splits every Portage operation in two, complicates the code path, and still
leaves the read path running as an unprivileged user that cannot see everything it needs. Rejected as
disproportionate for a single-operator host.

### 7. One uvicorn worker

`mcp.run("streamable-http")` starts exactly one worker and the SDK offers no `workers=`. For a single-operator
service this is the right shape: no session stickiness, no shared `requestState` key, no subscription bus.

Multi-worker deployment is explicitly out of scope. If it is ever needed, the `requestState` key and the server
name both have to be shared, and that is a change of its own.

### 8. Health endpoint stays dumb

The SDK never authenticates custom routes, so `/health` is open by construction. It returns a bare success
status and nothing else — no version, no paths, no package counts. Anything more turns an unauthenticated
endpoint into an information leak.

### 9. Authentication failures are integration-tested against a real server

The rejection paths are the security boundary. They are exercised end to end against a running server rather
than mocked, because the behaviour under test is the SDK's middleware ordering, which a mock would reproduce
only as an assumption.

## Risks / Trade-offs

- **[Risk] A single leaked credential is root-level package control of the host.** There is no scope, no
  expiry, and no interlock on destructive operations.
  → *Mitigation:* accepted by explicit decision and recorded in the spec so it reads as a choice. The loopback
  bind and host allowlist reduce the exposure surface; they do not reduce the impact of a leak.

- **[Risk] No expiry means no revocation short of replacing the credential and restarting.**
  → *Mitigation:* documented in the runbook. Rotation is a file replacement plus a restart.

- **[Risk] Secure defaults can be lost by a later edit.** Binding to a wildcard address silently disables the
  host allowlist that was never noticed.
  → *Mitigation:* decision 3 pins the configuration explicitly, and an integration test asserts the loopback
  bind and rejects a wildcard configuration.

- **[Risk] Running the HTTP stack as root widens the impact of any dependency vulnerability.**
  → *Mitigation:* decision 6 sandboxing, plus keeping the dependency surface small.

- **[Risk] The in-memory test client bypasses authorization entirely**, so a passing unit suite proves nothing
  about the gate.
  → *Mitigation:* decision 9 — integration tests run a real server over HTTP.

- **[Scope] Whether the deployed configuration keeps the development placeholder is the administrator's
  decision, not ours.** The project documents that the placeholder must be replaced and provides no mechanism
  to enforce it. Enforcing it would break `make run` without an escape hatch, and the exposure is local to an
  operator who chose to copy the example into place.

- **[Risk] `make test-integration` mutates the system by design**, building and removing packages named in
  `tests/packages_for_tests`. A miscurated entry could remove something the host depends on.
  → *Mitigation:* the list is curated for exactly that property, and the suite verifies before acting that the
  removal set is a subset of the list rather than trusting the curation. See the foundation change for the
  guard; the risk is recorded here because the destructiveness is a deliberate choice.

- **[Trade-off] Static tokens are weaker than OAuth.** Accepted: the deployment is single-operator on one
  machine, and the operational cost of an authorization server would be paid for no additional protection.

## Migration Plan

This is a new capability on an empty repository, so there is nothing to migrate.

1. Add configuration loading for `/etc/portage/mcp-gentoo.toml`, failing loudly when the file or its
   credential is missing.
2. Implement the verifier and wire server construction, pinning the loopback bind, port `1337`, and transport
   security.
3. Add the `/health` route.
4. Author the systemd unit under `deployment/gentoo/files/`. It runs the server and carries no credential.
5. Verify from the outside: an unauthenticated request is rejected, a misdirected `Host` is refused, and an
   authenticated request succeeds.
6. Confirm the log contains the rejection but not the credential.

**Rollback:** stop and disable the service. Nothing in the repository depends on the deployed configuration
existing.

## Open Questions

- **Whether a second credential should ever exist.** If a second trusted client appears, the binary access
  model may need revisiting. Deferrable until such a client exists.
  *Review at archive (2026-12-08):* stays deferred — there is one trusted client, and the binary model is
  recorded as an accepted risk in `docs/access.md` and ADR 0006. Revisit when a second client exists.
- **Whether the transport security settings should ever become configurable.** They are not. The localhost
  defaults are pinned in code, and the configuration carries only `server.host`, `server.port`, and
  `server.token`. An administrator who binds to an external interface or places the service behind a reverse
  proxy is making a deliberate deployment decision, and the resulting change to request filtering is theirs to
  reason about.
  *Review at archive (2026-12-08):* confirmed — the settings stay pinned in code; the reverse-proxy
  consequence (a real hostname must be named in the transport security settings, in code, before a proxy
  serves it) is documented in `docs/deployment.md`.