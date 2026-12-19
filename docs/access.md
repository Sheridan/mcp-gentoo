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
- **Configured-address bind.** The service listens on the address set as
  `server.host` — `localhost` or a specific IP address (loopback or a
  non-loopback interface address); the configuration loader refuses
  wildcards, scope ids, and hostnames. Loopback is the default and the
  shipped example value, and a loopback bind is not reachable from another
  machine; a non-loopback value is the administrator's own choice to
  expose the API to the network
  ([ADR 0037](adr/0037-administrator-chosen-bind-address.md)).
- **DNS-rebinding protection on.** Requests are accepted only when their
  `Host` addresses the configured bind address or a loopback address and,
  when an `Origin` header is present, that header matches the same
  addresses. A request from a browser page that happens to know the port
  cannot drive the API.
- **Rejection before any side effect.** A request without a valid credential
  is answered `401` before any tool logic runs and before any
  package-management operation is attempted. Rejections are logged with their
  cause; the credential itself never appears in the log.

**The service carries no TLS** — every byte, the bearer token included,
travels in the clear. A loopback bind keeps that exposure local; a
non-loopback bind on an untrusted network exposes the token to capture, so
protecting the exposed address:port combination — firewall rules, a VPN,
or a TLS-terminating proxy — is the administrator's responsibility.

## Binary access: a valid token is the whole API

Access is **not partitioned**. A request presenting the valid credential is
granted the entire API — read operations and write operations alike. There
are no scopes, no per-operation classes, and **no interlock or confirmation
step on destructive operations**: nothing stands between a valid token and
`emerge --nodeps --autouninstall deep`.

This is a deliberate acceptance of risk, recorded so that a future reader can
tell it was a decision and not an oversight:

> **A single leaked credential is equivalent to root-level package control of
> the host.** The loopback bind and the host allowlist reduce the exposure
> surface; they do not reduce the impact of a leak.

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