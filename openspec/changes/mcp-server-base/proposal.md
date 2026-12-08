# Proposal

## Why

The server will run as a root systemd service exposing an HTTP API that can install and remove packages
system-wide. Without an access gate, anything that can reach the port — including a malicious web page in the
operator's own browser — can drive `emerge` as root. The operator's stated requirement is that only an
authorized client may reach the API, and that an attacker must not be able to simply "pull" the endpoint
without credentials.

The MCP SDK 2.x already implements the resource-server half of this natively, so the gate is a small verifier
plus deliberate configuration rather than a subsystem worth building. The reason to do it now is that the
service cannot safely exist at all before the gate does: there is no version of this server that is both
useful and unauthenticated.

## What Changes

- Serve the MCP API over **Streamable HTTP** as a systemd service, not over stdio. This is a departure from the
  original framing of the logging rule, which assumed stdio; the rule itself survives, but for a different
  reason (journald collects stderr from a daemon).
- Verify a **static bearer token** through the SDK's `TokenVerifier` interface. One token, one trusted client.
- Configure `AuthSettings` with **no required scopes**. The access model is binary: a valid token grants the
  full API, an invalid or missing token grants nothing. Scope-based partial access was considered and rejected
  as unused machinery for a single-client deployment.
- Leave the SDK's **DNS-rebinding protection at its default**, which restricts accepted requests to
  `Host`/`Origin` values addressing localhost. This is the control that stops a browser-borne request.
- Bind to **`127.0.0.1` only**. Never `0.0.0.0`.
- Keep the credential **in the configuration file**, not in the environment and not in the unit file. One
  configuration source removes any possibility of the unit and the configuration disagreeing.
- Expose a **`/health`** route for the service manager. It is never authenticated by the SDK, so it must not
  disclose anything private.
- Reject unauthenticated requests **before any tool logic runs**, which is the SDK's existing behavior and
  must be preserved rather than worked around.

**Explicitly out of scope:** per-scope access control, and any interlock or confirmation step on destructive
operations. The decision recorded here is that a valid token grants the full API. This is a deliberate
acceptance of risk, not an oversight — see the Risks section of `design.md`.

## Capabilities

### New Capabilities

- `authorization`: controlling who may reach the MCP HTTP API and what an authenticated caller receives. Covers
  bearer-token verification, rejection of unauthenticated and misdirected requests, the loopback bind
  constraint, credential handling for the deployed service, and the non-disclosing health endpoint.

### Modified Capabilities

None. `openspec list --specs` returns an empty inventory; `add-project-foundation` declares no capabilities
either.

## Impact

**New code**

- A token verifier implementing the SDK's `TokenVerifier` protocol
- Server construction wiring `token_verifier=` and `auth=AuthSettings(...)` together — the SDK raises
  `ValueError` if either is passed without the other
- Transport configuration pinning the loopback bind and keeping DNS-rebinding protection enabled
- A `/health` route

**New deployment artifacts**

- A systemd unit running as root, carrying no credential
- A configuration file at `/etc/portage/mcp-gentoo.toml` in production, and
  `deployment/config.example.toml` in development, read by `make run` as-is
- Documentation of the production configuration path, the placeholder replacement requirement, and rotation

**Dependencies and constraints**

- Requires `add-project-foundation` for the `src/` layout, ruff/mypy configuration, Makefile targets, and the
  stderr-logging rule
- Uses the official `mcp` SDK 2.x, which pins `mcp-types==2.3.0` exactly
- Runs as root, so the systemd sandbox directives that constrain everything *except* Portage access are part
  of the delivered configuration

**Risk accepted**

A single leaked token is equivalent to root-level package control of the host, with no intermediate gate on
destructive operations. Recorded explicitly so that a future reader can tell this was a decision.