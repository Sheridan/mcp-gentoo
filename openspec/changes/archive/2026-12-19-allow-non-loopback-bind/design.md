# Design

## Context

See proposal.md — Why. The two code sites that enforce the loopback-only
posture today:

- `src/mcp_gentoo/config.py::_validate_host` — rejects every non-loopback
  `server.host` at load time (the error the administrator hit).
- `src/mcp_gentoo/server.py::TRANSPORT_SECURITY` — a module constant with
  `allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"]` and matching
  origins, passed to `server.streamable_http_app(transport_security=...)`.
  The SDK applies it in the session-manager request path, so a request whose
  `Host` addresses anything else gets `421` before the bearer-token check.

Verified environment constraints (installed SDK,
`.venv/.../mcp/server/transport_security.py`):

- `allowed_hosts`/`allowed_origins` match by exact value or by a `base:*`
  port-wildcard suffix (`"10.0.0.16:*"` matches `Host: 10.0.0.16:<any port>`).
  There is no allow-all pattern; the only way to accept every host is
  `enable_dns_rebinding_protection=False`.
- The `/health` custom route is a separate Starlette route outside the
  security-checked session-manager path; the bind address does not affect it.

## Goals / Non-Goals

**Goals:**

- `server.host` accepts any specific unicast address; the service binds it
  and serves requests addressed to it.
- The Host/Origin filter keeps working after the relaxation — derived from
  the configured address, not disabled.
- Loopback deployments (the default and the shipped example) behave exactly
  as before.

**Non-Goals:**

- TLS in the server. Exposure protection beyond the token gate (TLS proxy,
  VPN, firewall) stays the administrator's responsibility; the docs say so.
- Wildcard binds, hostnames other than `localhost`, rate limiting on token
  attempts, per-scope access — all explicitly out of scope.
- No new configuration keys: the allowlist is derived, not configured.

## Decisions

1. **Accept `localhost` plus specific unicast IP literals (v4/v6); refuse
   wildcards, scope ids, and other hostnames.** The operator's decision: the
   administrator chooses the address and owns the security of the
   address:port combination. Wildcards stay refused for two concrete
   reasons: the Host allowlist cannot be derived from a wildcard, and the
   SDK offers no allow-all pattern — accepting `0.0.0.0` would force
   `enable_dns_rebinding_protection=False`, silently dropping a protection
   that costs nothing to keep for specific addresses. A specific address is
   also an explicit choice; a wildcard silently exposes every interface.
   Hostnames beyond `localhost` are refused because the key takes an
   address, not a name to resolve at bind time.
   *Alternatives:* wildcard + disabled protection (rejected above);
   hostname support (rejected — DNS resolution at startup makes the bind
   ambiguous and the failure modes opaque).

2. **Derive the Host/Origin allowlist from the configured bind address,
   keeping the loopback entries.** `allowed_hosts` becomes the loopback
   default plus `<configured host>:*`; `allowed_origins` likewise with the
   `http://` scheme (bracketed for IPv6 literals, reusing the existing
   `_url_host` helper). Without this, the relaxation would start a server
   that rejects every remote request with `421` before the token gate — the
   feature would not work. The loopback entries stay even for a non-loopback
   bind because the SSH-tunnel access pattern (client → `localhost` tunnel →
   server's configured address) sends `Host: 127.0.0.1:*`; that pattern is
   the recommended path for cautious administrators and must keep working.
   Rebinding protection is preserved: a request whose `Host` addresses an
   unrelated name still gets `421`; the attacker's page cannot make the
   browser send `Host: 127.0.0.1` (the browser derives it from the URL).
   *Alternatives:* disable protection for non-loopback binds (rejected —
   loses a protection that derivation keeps intact); make the allowlist a
   config key (rejected — a new knob that can contradict the bind; derived
   values cannot).

3. **`TRANSPORT_SECURITY` stops being a module constant and becomes a
   function of the validated config** (`build_http_app`/`build_server`
   receive the config they already receive; the constant is replaced by a
   builder). The startup log line keeps announcing that DNS-rebinding
   protection is on — it stays true for every accepted bind.
   *Alternative:* keep the constant and add the derived entries per-request —
   rejected; the settings object is built once per serving run.

4. **Tests follow the project's tier rule.** Unit tests (Gentoo/Portage-free)
   cover loader acceptance/rejection and allowlist derivation for loopback
   and non-loopback hosts. The integration suite keeps the loopback socket
   test and gains a non-loopback bind case that discovers a non-loopback
   address at runtime and skips when the environment has none (the QEMU VM
   has one; a bare CI container may not). The existing unit tests
   `test_non_loopback_host_rejected` and
   `test_transport_security_pinned_to_loopback` invert to the new contract;
   the rejection cases (wildcard, scope id, hostname) survive with updated
   expectations.

5. **A new ADR (0037) records the policy reversal** — the loopback-only
   posture was a load-bearing decision (mcp-server-base design decision 3,
   echoed in ADR 0006 and ADR 0014); reversing it is exactly the kind of
   decision the project records. The ADR states the accepted risk (plaintext
   token on an untrusted network) and the mitigations that remain (token
   gate, derived Host/Origin filter, health route unchanged, wildcard
   refusal).

## Risks / Trade-offs

- [Risk] An administrator binds a non-loopback address on an untrusted
  network without TLS: the bearer token travels in cleartext, and an
  observer captures a credential that is equivalent to root-level package
  control (docs/access.md). → Mitigation: docs/access.md and
  docs/deployment.md state plainly that the service carries no TLS and that
  exposure beyond a trusted network requires a TLS-terminating proxy, VPN,
  or firewall; ADR 0037 records the accepted risk. The token gate and the
  Host/Origin filter keep working unchanged.
- [Risk] The derived allowlist could be read as weakening rebinding
  protection versus the loopback-pinned constant. → Mitigation: for loopback
  binds (the default) nothing changes at all; for non-loopback binds the
  allowlist is the configured address plus loopback — an unrelated `Host`
  still gets `421`. The protection's purpose (refuse requests addressed
  elsewhere) is preserved for every accepted configuration.
- [Trade-off] The spec no longer guarantees the service is unreachable from
  other machines; that property is now the administrator's responsibility.
  Recorded in the REMOVED requirement's Reason and in ADR 0037 so a future
  reader sees it was a decision.
- [Trade-off] No rate limiting on token attempts (unchanged by this
  change). Network exposure raises the value of a strong credential; the
  keygen tool already issues 256-bit credentials, and the docs keep telling
  administrators to use the generated one. Documented, not built.

## Migration Plan

No configuration or data migration: the default (`localhost`/loopback) and
the shipped example are unchanged, and existing loopback deployments behave
identically. Rollback is a config revert to a loopback `server.host` (or a
package downgrade); no state on disk depends on the new behavior.