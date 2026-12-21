# Design

## Context

See proposal.md — Why. The current state that shapes the approach:

- `src/mcp_gentoo/config.py:_validate_host` accepts `localhost` or a specific
  unicast IP and refuses scope ids, wildcards, and other hostnames (ADR 0037).
- `src/mcp_gentoo/server.py:build_transport_security` derives the Host/Origin
  allowlist as loopback defaults plus the configured address — possible only
  because the configured value is always a specific literal. `serve()` hands
  `config.host` to `uvicorn.Config`, which binds exactly one address.
- The MCP SDK's `TransportSecuritySettings` cannot express "any host": host
  entries support only a port wildcard (`addr:*`), and `http://*` origins are
  explicitly not wildcards. Verified in the installed SDK
  (`mcp/server/transport_security.py`): the POST Content-Type check runs
  **before** the rebinding-protection gate, so `enable_dns_rebinding_protection
  = False` disables exactly the Host/Origin checks and nothing else; the
  multiple-Host-header rejection lives inside the `validate_host` branch and is
  dropped with it.
- The QEMU VM's SLIRP NIC name is not stable between `enp0s2` and `eth0`
  (`tests/qemu/configuration/vm.network` matches by driver), and the VM NIC
  carries a link-local IPv6 address alongside `192.168.245.15`. Verified on a
  real host interface (`internal_0`): `10.0.0.10/8`, two `2001:470:...` global
  addresses (one `mngtmpaddr` privacy address), and `fe80::aaa1:59ff:fe88:94e3`
  — all with dynamic lifetimes.
- Unit tests are host-only and Gentoo/Portage-free; live bind coverage runs
  only in the QEMU VM (ADR 0014).

## Goals / Non-Goals

**Goals:**

- One validated `server.host` value that names a bind selection; the loader
  fails fast and loud on anything it cannot bind.
- Existing deployments behave byte-for-byte as before: specific-address binds
  keep today's uvicorn path and today's derived allowlist.
- The new bind kinds are testable: unit tests on the host cover validation and
  planning; the VM suite covers live sockets.

**Non-Goals:**

- No change to the token gate, `/health`, logging, drain, or keygen.
- No runtime re-enumeration of addresses (no reaction to DHCP/SLAAC rotation);
  restart remains the remedy — see Risks.
- No removal of the QEMU socat bridge (deliberately deferred; see proposal).
- No TLS or proxy work: protecting the widened surface stays the
  administrator's job (ADR 0037's recorded risk, widened).

## Decisions

### 1. Loader parses the vocabulary in a fixed order

Order in `_validate_host`: non-string → refuse; contains `%` → refuse scope id;
exact match `all` / `0.0.0.0` / `::` → accept as magic words; `localhost` →
accept; parses as a **specific** IP literal → accept — an unspecified-address
spelling like `::0` is refused, the wildcard binds being reachable only
through the exact magic words whose filter-off posture is documented;
`socket.if_nametoindex(name)` succeeds → accept as an interface name;
otherwise → refuse (hostname) with an error message that names the whole
vocabulary.

- Magic words match exactly and case-sensitively and are **reserved**: `all`
  is never an interface lookup, so a hypothetical interface named `all` cannot
  shadow the magic word.
- The interface-existence check runs at **load** time, not bind time. Evidence:
  the loader's style is fail-fast-at-load (every other key fails there), one
  error path (`ConfigError` naming the key) serves all bad values, and the
  check is unit-testable on any Linux host (`lo` always exists; a name like
  `nosuchif0` never does). Alternative — resolve at bind time — was rejected:
  two failure paths and a later, less obvious error.
- `if_nametoindex` also gives the canonical existence semantics the kernel
  uses; no name-syntax guessing.

### 2. The validated config carries a bind plan, not a string

The loader produces a normalized bind plan alongside the raw value:
`single(address)` (today's behavior), `v4-wildcard`, `v6-wildcard`,
`dual` (`all`), or `interface(addrs...)`. `serve()` switches on the kind:

- `single`: unchanged — the host string goes to `uvicorn.Config` exactly as
  today. Zero behavioral delta for existing deployments.
- wildcard / interface kinds: the process creates the sockets itself and hands
  them to uvicorn via `Server.serve(sockets=[...])` — the blessed multi-socket
  path; one process, one worker (mcp-server-base design decision 7 is kept).
  Binding several sockets on the same port across different addresses needs no
  `SO_REUSEPORT` inside one process.
- `0.0.0.0` → one `AF_INET` wildcard socket. `::` → one `AF_INET6` wildcard
  socket with `IPV6_V6ONLY=1`. `all` → both. Evidence for V6ONLY: Linux
  defaults to `bindv6only=0`, so a plain `::` socket would also accept
  IPv4-mapped connections — that would silently merge `::` into `all` and make
  the spec's "listens on no IPv4 address" false. Alternative — one dual-stack
  socket for `all` — was rejected: it makes `all` and `::` differ by a single
  flag and untestable in isolation; two explicit sockets keep each kind's
  semantics directly observable.
- Socket creation failure (e.g. no IPv6 on the host while binding `all`)
  fails startup loudly; no silent family fallback — consistent with the
  loader's fail-loud style.

### 3. Interface enumeration: ctypes `getifaddrs(3)`, prefix-filtered

One `getifaddrs(3)` call via ctypes returns per-interface IPv4 and IPv6
addresses in a single, dependency-free step. Alternatives rejected:
`psutil.net_if_addrs` (a C-extension runtime dependency for one query — the
project adds dependencies sparingly), `/proc/net/if_inet6` + `SIOCGIFCONF`
ioctl (two sources, two parsers, scope handling in userspace). The project is
Gentoo-only, so a Linux-only API is not a portability concern.

Filters, applied to the enumeration result:

- IPv6: keep `2000::/3` (global unicast), `fc00::/7` (ULA), and
  `::1/128` (loopback — `lo` must enumerate symmetrically with its
  `127.0.0.1`, and loopback needs no scope id either); drop
  `fe80::/10` (link-local). Dropping link-local is what makes the whole
  feature scope-id-free — no `sin6_scope_id` binds anywhere. Evidence: the
  verified host interface keeps `2001:470:70c8:1::a` and
  `2001:470:70c8:1024:aaa1:59ff:fe88:94e3` (both `2000::/3`), drops
  `fe80::aaa1:59ff:fe88:94e3`. The kernel's `scope` label from `ip addr` is
  deliberately **not** the filter: the kernel labels `10.0.0.10` "scope
  global" too — scope marks the reachability domain, the filter is prefix-based.
- IPv4: keep every assigned address; drop `169.254.0.0/16` (APIPA link-local —
  the same principle as `fe80::/10`, applied by analogy).
- An interface that exists but yields zero bindable addresses fails startup
  naming the key: a service that listens nowhere while reporting success is
  worse than a loud failure.

### 4. Transport security splits by bind kind

- `single`: unchanged — `enable_dns_rebinding_protection=True` with the derived
  allowlist (loopback defaults + configured address), ADR 0037's mechanism.
- wildcard / interface: `enable_dns_rebinding_protection=False`. Verified
  against the installed SDK: the Content-Type check for POSTs runs before the
  gate, so exactly the Host/Origin checks switch off (operator's choice B);
  the body-size limit and the token gate are separate layers and unaffected.
  Accepted loss, recorded: the SDK's multiple-Host-header rejection (a request
  smuggling hardening) lives inside the `validate_host` branch and goes with
  it. Alternative — keep protection on and set both `validate_*` flags false —
  is behaviorally identical here (the duplicate-Host check is inside the same
  branch either way), so the single switch was chosen: the intent ("this bind
  has no Host/Origin filtering") reads unambiguously in code and logs.

### 5. ADRs

- New **ADR 0038** records the load-bearing decisions: the widened vocabulary,
  the filter-off posture for non-specific binds and its accepted risk (bearer
  token alone over cleartext HTTP on the widened surface), the global+ULA
  enumeration rule, and `IPV6_V6ONLY` for `::`. It supersedes ADR 0037's
  wildcard refusal — 0037's other commitments (admin-chosen bind, derived
  allowlist for specific addresses, loopback default and example) survive.
- **ADR 0014** gets an inline superseded note on the bridge rationale
  ("the config loader rejects wildcard binds, so a socat bridge..."): the
  bridge stays, but its reason is now hostfwd reachability (SLIRP delivers only
  to non-loopback guest addresses) plus running the shipped example config
  as-is. Project convention allows this — ADR 0014 already carries an inline
  note about superseded ADR 0011.

### 6. Test placement

- Unit (host, no Gentoo/Portage): loader vocabulary — `all`, `0.0.0.0`, `::`
  accepted; `lo` accepted as an interface; `nosuchif0` refused naming the key;
  scope id and foreign hostnames still refused; `test_wildcard_host_rejected`
  inverted. Transport security per bind kind. Bind-plan derivation per kind.
- Integration (VM only, ADR 0014): live wildcard/interface binds; the
  interface test discovers the NIC name at runtime via `/sys/class/net`
  (excluding `lo`) — hardcoding `eth0`/`enp0s2` is forbidden by the verified
  naming instability; filter-off observed as "foreign `Host` + valid
  credential processes, no credential → `401`"; unknown interface → exit 1
  naming the key.

## Risks / Trade-offs

- [Host/Origin filtering is gone for non-specific binds] → Operator's explicit
  choice; the token gate (`401` before any MCP processing) remains; ADR 0038
  records the accepted risk and the admin mitigations (firewall, VLAN, VPN,
  TLS-terminating proxy) exactly as ADR 0037 did for widened specific binds.
- [Snapshot staleness: interface addresses carry lifetimes — verified
  dynamic DHCP/SLAAC addresses on the reference host, `mngtmpaddr` privacy
  addresses rotating on a ~24 h cycle] → When an address expires or is
  removed, sockets bound to it stop receiving new connections at that address
  until restart. Inherent to binding specific addresses (today's DHCP-assigned
  `10.0.0.16` under ADR 0037 has the same fate); documented in
  `docs/deployment.md`, not papered over. No lifetime filtering: temporary
  addresses are legitimate global addresses.
- [`::` semantics depend on `IPV6_V6ONLY` being set] → The integration suite
  asserts `::` listens on no IPv4 address; a regression fails the VM run.
- [The multiple-Host-header smuggling guard disappears with the filter] →
  Recorded in ADR 0038; the token gate still stands between an attacker and
  any package operation, and the admin-chosen exposure is the trade.
- [`getifaddrs` via ctypes is hand-rolled FFI] → Bounded surface (one call,
  fixed structs), covered by unit tests against the live host interface and
  the VM suite; the alternative dependencies were heavier than the FFI.

## Migration Plan

Non-breaking by construction: every value the loader accepts today stays
accepted and behaves identically (`single` plan, unchanged code path); the
default and shipped example remain `127.0.0.1`. Rollback is a revert — no
state, no config rewrite, no data migration. Administrators opt into the new
surface by editing `server.host`; nothing moves unless they say so.

## Open Questions

None that change specs, approach, or tasks. The deferred QEMU simplification
(drop the socat bridge, bind the VM service directly) is a separate change by
decision, not an open question.