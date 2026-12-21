# Access model

The service can install and remove packages as root, so its API is closed to
every caller that does not present a valid credential. This page states the
model, the risks it accepts, and why the transport is what it is. The
decision record is
[ADR 0006](adr/0006-static-token-authorization.md); the formal requirements
live in the `authorization` capability spec.

## The gate

- **Static bearer token.** One credential, configured as `server.token` in
  `/etc/portage/mcp-gentoo.toml`, verified against each request's
  `Authorization: Bearer` header with a constant-time comparison. There is no
  expiry and no revocation short of replacing the credential and restarting
  the service — rotation is documented in
  [Deployment](deployment.md#credential).
- **Configured bind.** The service listens on what `server.host` names:
  `localhost`, a specific IP address (loopback or a non-loopback interface
  address), `all` (every address of the machine, IPv4 and IPv6), `0.0.0.0`
  (every IPv4 address), `::` (every IPv6 address), or the name of a network
  interface (all of its bindable addresses — link-local ones are skipped).
  The loader refuses IPv6 scope ids, hostnames that name no interface, and
  interface names the machine does not have. Loopback is the default and
  the shipped example value, and a loopback bind is not reachable from
  another machine; any wider value is the administrator's own choice to
  expose the API to the network
  ([ADR 0037](adr/0037-administrator-chosen-bind-address.md),
  [ADR 0038](adr/0038-wildcard-bind-vocabulary.md)).
- **DNS-rebinding protection — specific-address binds only.** When
  `server.host` is a specific address, requests are accepted only when
  their `Host` addresses that address or a loopback address and, when an
  `Origin` header is present, that header matches the same addresses; a
  request from a browser page that happens to know the port cannot drive
  the API. The `all`, `0.0.0.0`, `::`, and interface binds name no literal
  the allowlist could carry, so they run **without** Host/Origin
  filtering — for them the bearer-token gate above is the sole access
  control ([ADR 0038](adr/0038-wildcard-bind-vocabulary.md)).
- **Rejection before any side effect.** A request without a valid credential
  is answered `401` before any tool logic runs and before any
  package-management operation is attempted. Rejections are logged with their
  cause; the credential itself never appears in the log.

**The service carries no TLS** — every byte, the bearer token included,
travels in the clear. A loopback bind keeps that exposure local; a wider
bind on an untrusted network exposes the token to capture. The exposure
grows with the bind choice — and for the `all`, `0.0.0.0`, `::`, and
interface binds the Host/Origin filter no longer narrows it either, so the
token gate stands alone on the whole widened surface. Protecting the
exposed address:port combination — firewall rules, a VLAN, a VPN, or a
TLS-terminating proxy — is the administrator's responsibility
([ADR 0038](adr/0038-wildcard-bind-vocabulary.md)).

## Binary access: a valid token is the whole API

Access is **not partitioned**. A request presenting the valid credential is
granted the entire API — read operations and write operations alike. There
are no scopes, no per-operation classes, and **no interlock or confirmation
step on destructive operations**: nothing stands between a valid token and
`emerge --nodeps --autouninstall deep`.

This is a deliberate acceptance of risk, recorded so that a future reader can
tell it was a decision and not an oversight:

> **A single leaked credential is equivalent to root-level package control of
> the host.** The loopback bind and the host allowlist (specific-address
> binds) reduce the exposure surface; they do not reduce the impact of a
> leak.

Scope-based partial access was considered and rejected: a token that is valid
at all is valid for everything Portage can do, and partial access would
create the illusion of a boundary that root privileges do not actually
provide. If a second trusted client ever appears, the binary model may need
revisiting — that is an open question in the change's design, deferred until
such a client exists.

## Why Streamable HTTP, and why not stdio

The server is served over **Streamable HTTP** as a systemd daemon, never over
stdio. The reasoning, in order of weight:

1. **The SDK's authorization does not apply over stdio at all.** Bearer-token
   verification is an HTTP concern: it lives in the HTTP middleware chain. An
   in-memory or stdio client connects straight to the MCP application with no
   middleware in front of it — a stdio deployment of this server would be an
   unauthenticated root API, which the model above forbids. The same is true
   of the SDK's in-memory test client, which is why the gate is verified
   against a real HTTP server and not in-process.
2. **The service is a daemon.** It runs as a root systemd service on one
   operator's machine, its stderr collected by journald; HTTP is the transport
   that fits that shape — one process, many clients over the loopback
   interface, restarts that do not take clients' processes with them.
3. **Per-request authentication fits the protocol.** Current protocol
   revisions removed the session handshake, so authentication is inherently
   per-request; there is no session to authenticate, which suits a
   single-worker daemon.

The consequence for testing is recorded in the design: a security boundary
that is only unit-tested is not verified, so the rejection paths — missing
credential, wrong credential, misdirected `Host`, foreign `Origin` — are
exercised end to end against a running server.