# 0037. The administrator chooses the bind address

The loopback-only bind — `server.host` accepted loopback addresses and
nothing else — was a proxy for "trusted callers only". It blocked
legitimate deployments: a fresh Gentoo install with a real network
interface failed startup with
`[server].host '10.0.0.16' is not a loopback address` (observed in the
journalctl of `mcp-gentoo.service`), and the shipped artifacts already
described a non-loopback bind as an administrator choice — `INSTALL.md`
("may bind a non-loopback interface") and the ebuild unit's comment — so
the code contradicted its own documentation. The decision reverses the
posture: **the service binds the address `server.host` configures**, and
reachability beyond loopback is the administrator's responsibility, taken
with the exposure surface they choose (firewall, VLAN, VPN).

What this commits to:

- **`server.host` takes a specific address**: `localhost` or any specific
  IP address (IPv4 or IPv6, loopback or a non-loopback interface
  address). Wildcards, IPv6 scope ids, and hostnames are still refused:
  a wildcard has no derivable Host allowlist (below), and the key takes
  an address, not a name to resolve at bind time.
- **The Host/Origin allowlist is derived from the bind address**, not
  pinned to loopback: the loopback defaults plus the configured address.
  DNS-rebinding protection stays on for every accepted bind, the loopback
  access pattern (an SSH tunnel to `localhost`) keeps working, and a
  request whose `Host` addresses anything else still gets `421`.
- **The default and the shipped example stay loopback**: existing
  loopback deployments behave exactly as before; this is a relaxation,
  not a breaking change.

**Accepted risk, recorded:** the service carries no TLS. An administrator
who binds a non-loopback address on an untrusted network sends the bearer
token in cleartext, and a captured credential is equivalent to root-level
package control of the host (docs/access.md). The mitigations that remain:
the token gate (`401` before any MCP processing), the derived Host/Origin
filter, the wildcard refusal, and the unchanged bare `/health` route.
Protecting the exposed address:port combination beyond those gates — a
TLS-terminating proxy, a VPN, a firewall — is the administrator's job;
the docs say so plainly.

Relation to the earlier decisions:

- **mcp-server-base design decision 3** pinned transport security to the
  loopback-only posture. The pinning stays — the allowlist is still
  code, never a configuration key, so it cannot contradict the bind —
  but its value is now derived from the configured `server.host` instead
  of being a loopback constant.
- **ADR 0006** (static-token authorization) is untouched: the gate, the
  binary access model, and the accepted leak risk are unchanged; only the
  network surface the gate faces widens with the administrator's choice.
- **ADR 0014** (QEMU test environment) exposed the VM's service through a
  socat bridge precisely because the loader refused wildcard binds; that
  harness shape is unchanged, and the integration suite now also covers a
  direct non-loopback bind.

Superseded claims:

- "The service is reachable only over loopback" (the `authorization`
  spec) and the "Loopback-only bind" gate item in `docs/access.md` —
  replaced by the administrator-chosen bind address requirements and the
  pages updated with them.