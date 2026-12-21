# 0038. The wildcard bind vocabulary

ADR 0037 let the administrator choose the bind address but refused
wildcards, because a wildcard has no derivable Host/Origin allowlist. The
refusal pushed an administrator who wants "every address" or "this
interface" to pin an exact literal — a value that breaks when addresses
change (DHCP, renumbering) and cannot express "whatever this machine has"
at all. This decision widens the vocabulary and answers the allowlist
question head-on: for binds where no literal names the allowlist, the
filter switches off and the bearer-token gate stands alone.

What this commits to:

- **`server.host` accepts five more value kinds** — `all` (every address
  of the machine, IPv4 and IPv6), `0.0.0.0` (every IPv4 address), `::`
  (every IPv6 address), and a network interface name (all of its bindable
  addresses). The magic words are reserved and case-sensitive: `all` is
  never an interface lookup. Every value the old vocabulary accepted stays
  accepted and behaves identically; the default and the shipped example
  remain loopback. Still refused, startup failing naming the key: IPv6
  scope ids, non-strings, unspecified-address spellings (`::0` — the
  wildcard binds are the exact magic words only), hostnames that name no
  interface, and interface names the machine does not have (checked at
  load time with `socket.if_nametoindex`).
- **The Host/Origin posture splits by bind kind.** Specific-address binds
  keep ADR 0037's mechanism: DNS-rebinding protection on, the allowlist
  derived as the loopback defaults plus the configured address. The
  `all`, `0.0.0.0`, `::`, and interface binds run with
  `enable_dns_rebinding_protection=False` — the token gate (`401` before
  any MCP processing) is their sole access control. Accepted loss,
  recorded: the SDK's multiple-Host-header rejection (a request-smuggling
  hardening) lives inside the `validate_host` branch and goes with the
  filter.
- **Interface enumeration keeps the routable scopes plus loopback**: one
  `getifaddrs(3)` call via ctypes; IPv6 keeps `2000::/3` (global
  unicast), `fc00::/7` (ULA), and `::1` (loopback — symmetric with the
  `127.0.0.0/8` the IPv4 side keeps, and scope-id-free like every other
  kept address); `fe80::/10` is dropped, so no scope-id bind is ever
  needed. IPv4 keeps every address except the APIPA `169.254.0.0/16`. An
  interface that yields no bindable address fails startup naming the key.
  The address set is a startup snapshot: addresses that expire or rotate
  stop receiving new connections until restart — the same fate a pinned
  DHCP literal always had.
- **`::` binds with `IPV6_V6ONLY=1`.** Linux defaults `bindv6only` to 0,
  so a plain `::` socket would also accept IPv4-mapped connections and
  silently merge `::` into `all`; the explicit flag keeps each kind's
  semantics directly observable. Wildcard and interface binds create
  their sockets in-process and hand them to uvicorn via
  `Server.serve(sockets=[...])`; a socket-creation failure aborts startup
  — no silent family fallback.

**Accepted risk, recorded:** the service carries no TLS, and a non-specific
bind widens what that means — the bearer token travels in the clear to
every address the machine has, with no Host/Origin filter in front of it.
An administrator who binds `all`, `0.0.0.0`, `::`, or an interface on an
untrusted network accepts exactly that. The mitigations that remain: the
token gate, the unchanged bare `/health` route, and everything the
administrator builds around the host — firewall, VLAN, VPN, a
TLS-terminating proxy (docs/access.md).

Relation to the earlier decisions:

- **This supersedes ADR 0037's wildcard refusal** — its one reason ("a
  wildcard has no derivable Host allowlist") is answered by switching the
  filter off where no allowlist is derivable. 0037's other commitments
  survive untouched: the administrator-chosen bind, the derived
  allowlist for specific addresses, the loopback default and example, and
  the recorded no-TLS risk.
- **ADR 0014** (QEMU test environment) exposed the VM's service through a
  socat bridge "because the loader refused wildcard binds" — that rationale
  is superseded; the bridge stays for its real reasons (QEMU hostfwd
  reaches only non-loopback guest addresses, and the VM runs the shipped
  example config as-is). Dropping the bridge is deferred to a separate
  change by decision.
- **ADR 0006** (static-token authorization) is untouched: for non-specific
  binds the gate is not one mitigation among several — it is the only one,
  which is precisely what this ADR records.

Superseded claims:

- "Wildcard addresses … are refused" (the `authorization` spec and the
  docs that repeated it) — replaced by the acceptance scenarios above and
  the filter-off posture.
