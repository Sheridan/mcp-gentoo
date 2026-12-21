# Proposal

## Why

`server.host` accepts only `localhost` or a specific unicast address: the loader
refuses wildcard addresses and interface names (ADR 0037), so an administrator who
wants the service on every address — all IPv4, all IPv6, dual-stack, or every
address of one interface — must know and pin an exact literal, which breaks when
addresses change (DHCP, renumbering) and is impossible to express for "whatever
this machine has". ADR 0037 refused wildcards for one reason: a wildcard has no
derivable Host/Origin allowlist. This change adopts the widened vocabulary and
answers that question head-on: for binds where no literal names the allowlist,
the Host/Origin filter switches off and the bearer-token gate stands alone.

This is a spec-level behavior change, not tooling: the `authorization`
requirements on bind acceptance and request filtering change (no `skip_specs`).

## What Changes

- `server.host` accepts four new value kinds (non-breaking — every value valid
  today stays valid, `localhost` remains the default, the shipped example stays
  loopback):
  - `all` — listen on all available addresses, IPv4 and IPv6, every interface;
  - `0.0.0.0` — all IPv4 addresses;
  - `::` — all IPv6 addresses;
  - an interface name (e.g. `eth0`) — all addresses of that interface.
- Interface expansion keeps IPv6 global unicast (`2000::/3`), Unique Local
  (`fc00::/7`), and loopback (`::1`); link-local `fe80::/10` addresses are
  skipped, so no scope-id bind is ever needed. IPv4 addresses of the interface are bound
  except link-local `169.254.0.0/16` (the same principle); an interface that
  yields no bindable address fails startup.
- Host/Origin posture splits by bind kind: specific-address binds keep the derived
  allowlist (loopback + configured address, unchanged); `all`, `0.0.0.0`, `::`,
  and interface binds run with Host/Origin validation off — the bearer-token gate
  (`401` before any MCP processing) is the sole access control for them. A new
  ADR records the posture and supersedes ADR 0037's wildcard refusal.
- Still refused, startup fails naming the key: IPv6 scope ids (`::1%lo`),
  hostnames other than `localhost`, non-string values, and interface names that
  do not exist on the machine at startup. The magic words take precedence over
  interface names (`all` is reserved, never an interface lookup).
- QEMU harness: shape unchanged. The socat bridge and the VM service's loopback
  config stay; ADR 0014's stale rationale ("the loader refuses wildcard binds,
  so a socat bridge...") gets a superseded note — the bridge exists because QEMU
  hostfwd only reaches non-loopback guest addresses and the VM runs the shipped
  example config as-is. Removing the bridge is now possible and deliberately
  deferred to a separate change.
- Docs describe the new vocabulary: `docs/access.md`, `docs/deployment.md`,
  `INSTALL.md`, and the `server.host` comment in `deployment/config.example.toml`.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `authorization`:
  - *The service listens on the configured address* — gains scenarios for
    `all`, `0.0.0.0`, `::`, and interface-name binds.
  - *Only specific bind addresses are accepted* — rewritten for the new
    vocabulary: the wildcard-refusal scenarios are replaced by acceptance;
    unknown interface names are refused.
  - *Only requests addressed to the local machine are accepted* — the
    Host/Origin rule now states its scope: the derived allowlist applies to
    specific-address binds; for wildcard and interface binds no Host/Origin
    check applies and the credential gate alone guards the endpoint.

## Impact

- Code: `src/mcp_gentoo/config.py` (`_validate_host` and the bind plan it
  produces), `src/mcp_gentoo/server.py` (`build_transport_security`, and the
  serve path — socket creation for wildcard/interface binds, which uvicorn's
  single-host string cannot express).
- Tests: `tests/unit/test_config.py` (wildcard-refusal test inverted; acceptance
  cases for the new values, interface names via `lo` on the host),
  `tests/unit/test_server.py` (transport-security derivation per bind kind),
  `tests/integration/test_server_live.py` (wildcard startup test inverted; new
  bind tests — the suite runs only in the QEMU VM, ADR 0014).
- Docs/ADR: one new ADR (supersedes ADR 0037's wildcard refusal); a superseded
  note in ADR 0014; `docs/access.md`, `docs/deployment.md`, `INSTALL.md`,
  `deployment/config.example.toml`.
- Conventions touched: deployment (example-config comment), docs. Logging,
  Portage access, secrets, and packaging are untouched.
- Environment constraints verified during exploration, not assumed: IPv6 literal
  binds already work end-to-end (the unit suite accepts `2001:db8::1`; the
  integration suite binds `::1` live in the VM and passes), so the IPv6 delta is
  the wildcard and interface kinds, not IPv6 per se; the VM's SLIRP NIC name is
  not stable between `enp0s2` and `eth0` (`vm.network` matches by driver), so
  interface tests must discover the name at runtime; the VM NIC almost certainly
  carries a link-local IPv6 address alongside `192.168.245.15`, so the
  interface-bind path meets the link-local case in the VM immediately; QEMU
  hostfwd delivers only to non-loopback guest addresses, which is why the socat
  bridge exists regardless of loader policy.
- Dependencies: the interface-address enumeration mechanism (stdlib
  ioctl/fcntl versus a dependency) is a design decision; no new runtime
  dependency is assumed here.
- Unaffected: the QEMU harness scripts (bridge, hostfwd, health gates), the
  keygen tool, the token gate, and the `/health` route.