# Proposal

## Why

An administrator who installs mcp-gentoo on a machine with a real network
interface cannot serve clients from other machines: the configuration loader
rejects every non-loopback `server.host` and startup fails with
`[server].host '10.0.0.16' is not a loopback address` (observed on a fresh
Gentoo install, journalctl of `mcp-gentoo.service`). The service already
carries a bearer-token gate; the loopback-only bind was a proxy for
"trusted callers only", but it also blocks legitimate deployments where the
administrator chooses the exposure surface themselves (firewall, VLAN, VPN)
and takes responsibility for it. The shipped artifacts already describe a
non-loopback bind as an administrator choice — `INSTALL.md` ("may bind a
non-loopback interface") and the ebuild unit's comment ("the administrator
may bind a non-loopback interface at their choice") — so the code
contradicts its own documentation.

## What Changes

- `server.host` accepts any specific unicast address: `localhost`, the
  loopback addresses, and any non-loopback interface address such as
  `10.0.0.16`. Wildcard addresses (`0.0.0.0`, `::`), IPv6 scope ids, and
  non-address strings remain rejected, and startup still fails naming the
  key. Hostnames beyond `localhost` are not accepted: the key takes an
  address, not a name to resolve.
- The DNS-rebinding Host/Origin allowlist is derived from the configured
  bind address instead of being pinned to loopback in code. A request is
  accepted when its `Host` addresses the configured address (loopback
  entries stay allowed); a request addressed elsewhere is still refused with
  `421`/`403` before MCP processing. Without this piece the relaxation would
  start a server that rejects every remote request with `421` before the
  token gate is ever consulted.
- Policy reversal recorded in the `authorization` spec and a new ADR: the
  service binds the configured address, and reachability beyond loopback is
  the administrator's responsibility. This is a relaxation, not a breaking
  change: the default and the shipped example stay loopback, and existing
  loopback deployments behave exactly as before.

Environment constraints verified during exploration (not assumed):

- The MCP SDK's `TransportSecuritySettings` (installed SDK,
  `mcp/server/transport_security.py`) matches `allowed_hosts` by exact value
  or by a `base:*` port-wildcard suffix; it offers no allow-all pattern.
  Deriving the allowlist from the configured address therefore keeps
  rebinding protection intact for every accepted bind; a wildcard bind would
  have required disabling the protection entirely — one more reason
  wildcards stay rejected.
- The SDK applies the Host/Origin checks in the session-manager request path
  (the `/mcp` endpoint); the unauthenticated `/health` custom route is a
  separate Starlette route and stays unaffected by the bind address.

## Capabilities

### New Capabilities

(None — this change modifies an existing capability's requirements.)

### Modified Capabilities

- `authorization`: the requirement "The service is reachable only over
  loopback" is replaced by one stating that the service listens on the
  configured address — specific addresses only, wildcards refused at
  startup. The requirement "Only requests addressed to the local machine are
  accepted" is redefined: the local machine is the configured bind address
  (loopback by default), so the Host/Origin filter follows the configuration
  instead of a loopback-only constant.

## Impact

- **Code**: `src/mcp_gentoo/config.py` (`_validate_host`),
  `src/mcp_gentoo/server.py` (`TRANSPORT_SECURITY` built from the validated
  config; the startup log line that announces the transport-security
  posture), error wording in `src/mcp_gentoo/__main__.py`'s failure path.
- **Deployment artifacts**: `deployment/config.example.toml` host comments;
  the ebuild `mcp-gentoo.service` comment becomes accurate without edits.
- **Docs**: `docs/access.md` (the "Loopback-only bind" section),
  `docs/deployment.md` (the `server.host` row), `INSTALL.md` (host
  guidance); a new ADR (next number, 0037) records the policy reversal and
  its relation to ADR 0006 and ADR 0014.
- **Tests**: unit tests for host validation and transport security invert or
  extend (`test_non_loopback_host_rejected`,
  `test_transport_security_pinned_to_loopback`); the integration suite gains
  a non-loopback bind case and the Host-filter behaviour for it. Unit tests
  stay Gentoo/Portage-free.
- **Conventions untouched**: secrets (the token gate, its generation, and
  redaction), logging (stderr-only, config-driven level), and Portage access
  are not modified. No MCP tool is added, renamed, or removed, so
  `tests/prompts/` and the README tools section are not affected.