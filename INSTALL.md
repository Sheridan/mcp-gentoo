# Installing mcp-gentoo in production

A production-installation guide for a Gentoo host. The project ships its
installation as a Gentoo overlay under `deployment/gentoo/`: one
`emerge =app-admin/mcp-gentoo-0.8.0` installs the server, the credential
utility, the systemd unit, the documentation, and — on a first install — a
working configuration carrying a freshly generated bearer credential. The
operational decisions remain the administrator's: whether and when to enable
the service, where it binds, and what its protection rules are.

The service is a root daemon serving MCP over Streamable HTTP with a
bearer-token gate, bound to loopback by default, configured by a single TOML
file. All of its logging goes to stderr and journald collects it
([ADR 0002](docs/adr/0002-stderr-only-logging.md)). The packaging decisions
themselves are recorded in
[ADR 0026](docs/adr/0026-gentoo-packaging.md).

## What you need

| Requirement | Why |
|---|---|
| A Gentoo host with a current tree | The server imports the system `portage` Python library; a PyPI-installed copy resolves its data paths inside a virtualenv where nothing exists ([ADR 0001](docs/adr/0001-portage-system-site-packages.md)). The ebuild installs into the system Python that carries `portage` — no virtualenv, no path adjustments. |
| systemd | The package ships `mcp-gentoo.service` (the source unit lives at `deployment/gentoo/app-admin/mcp-gentoo/files/mcp-gentoo.service`); the ebuild installs it to `/usr/lib/systemd/system/`. |
| root for the service | Portage requires root, and the filesystem tools need root's full reach — the unit runs as root, without a sandbox ([ADR 0013](docs/adr/0013-filesystem-sandbox-removal.md)). The interim guards are the server's own: the protection model, the hard-coded rules, the bind-address validation, the bearer token. |

## Install the package

The project's development overlay lives in the project repository at
`deployment/gentoo/`. It carries `app-admin/mcp-gentoo` — the versioned
ebuild for the current release and the live ebuild tracking the repository —
plus the three `dev-python` ebuilds the main tree lacks — `mcp`,
`mcp-types`, and `sse-starlette` — so the closure resolves without any other
overlay.

1. **Connect the overlay** — `/etc/portage/repos.conf/mcp-gentoo.conf`:

   ```ini
   [mcp-gentoo]
   location = /path/to/your/mcp-gentoo-checkout/deployment/gentoo
   auto-sync = no
   ```

   `auto-sync = no` because the overlay travels with the project checkout:
   updating it is a `git pull` in that checkout, not an emerge sync.

2. **Accept the keywords** — the overlay's `dev-python` packages carry
   unstable keywords (`~amd64 ~arm64`) and the release ebuild carries the
   same unstable keywords, so a stable host needs
   `/etc/portage/package.accept_keywords/mcp-gentoo`:

   ```
   =app-admin/mcp-gentoo-0.8.0 ~amd64
   =dev-python/mcp-2.4.0 ~amd64
   =dev-python/mcp-types-2.4.0 ~amd64
   =dev-python/sse-starlette-3.7.1 ~amd64
   ```

   On arm64, use the `~arm64` pins instead.

3. **Emerge the release**:

   ```console
   emerge =app-admin/mcp-gentoo-0.8.0
   ```

   The atom is pinned on purpose: Portage ranks the live ebuild (`9999`)
   above any release, so the bare atom would track the repository. To run
   bleeding-edge master instead, accept `=app-admin/mcp-gentoo-9999 **`
   and emerge the bare atom — the live ebuild clones the repository at merge
   time.

   Build note: the main tree's `pydantic` builds `pydantic-core` from Rust
   source (maturin/cargo) — unless a binhost provides a binary for it, the
   merge pulls the Rust toolchain and the build takes a while. That is a
   property of the dependency chain, not of this project's code.

### What the merge installs

| Path | Content |
|---|---|
| `/usr/bin/mcp-gentoo-server` | the server entry point — a console script of the system Python carrying `portage` |
| `/usr/bin/mcp-gentoo-keygen` | the credential-generation utility |
| `/usr/lib/systemd/system/mcp-gentoo.service` | the service unit |
| `/usr/share/doc/mcp-gentoo-0.8.0/` | the full documentation set: README, INSTALL, DEVELOPMENT, the `docs/` tree, and `config.example.toml` |
| `/etc/portage/mcp-gentoo.toml` | the configuration — created on a first install, when no configuration existed before (see below) |

### Configuration and credential bootstrap

When no configuration exists at `/etc/portage/mcp-gentoo.toml`, the merge
installs the documented example there (mode `0600`, `root:root`) and replaces
its placeholder credential with a freshly generated 256-bit bearer credential
— `mcp-gentoo-keygen` performs the replacement. The value is never printed;
read `server.token` from the file when a client needs it.

A configuration that already exists is never rewritten. The one exception is
a file that still carries the development placeholder: its credential is
replaced, because the placeholder must never reach production. An
administrator-created configuration — real credential or placeholder — keeps
its ownership and mode.

The configuration is a CONFIG_PROTECT-protected package file. On an upgrade
whose template changed, a modified configuration stays in place and the new
template lands beside it as a pending `._cfgNNNN_` file (for example
`._cfg0000_mcp-gentoo.toml`) to reconcile — the pending file carries the
template (with its placeholder), never your credential.

## Configure the service

The configuration is a single TOML file at **`/etc/portage/mcp-gentoo.toml`**
— after a first install it exists, mode `0600`, carrying a real credential.
The keys worth reviewing:

1. `server.host` / `server.port` — the default is loopback
   (`127.0.0.1:1337`). Accepted: `localhost`, a specific IP address
   (loopback or an interface address), `all` (every address of the
   machine), `0.0.0.0` (every IPv4 address), `::` (every IPv6 address),
   or a network interface name; scope ids and hostnames that name no
   interface are refused. To serve clients on other machines, set
   `server.host` to this machine's interface address, a wildcard, or an
   interface name. Wildcard and interface binds run without the
   Host/Origin filter — the bearer token is their only gate;
   specific-address binds keep the derived Host/Origin allowlist. An
   interface bind snapshots the interface's addresses at startup: an
   address that expires or rotates stops receiving new connections until
   you restart the service. It carries no TLS, so protect the exposed
   address:port combination with a firewall, a VPN, or a TLS-terminating
   proxy ([docs/access.md](docs/access.md)).
2. `server.token` — already a real credential; never re-commit the example's
   placeholder.
3. The optional sections — `[repositories]` (where added repositories land),
   `[protected_paths]` (extra filesystem-protection patterns), `[read_limits]`
   (the range-mode scan cap), `[fetch]` (bounds for `fetch_url`),
   `[extraction]` (bounds for `extract_package_source`), `[logging]` — are
   documented in comments in the installed `config.example.toml` (also under
   `/usr/share/doc/`). A wrong-typed or invalid value fails startup naming
   the key.

The log level is a configuration key: `[logging] level`, one of `fatal` /
`error` / `warning` / `info` / `debug` (default `info`) — see
[docs/logging.md](docs/logging.md).

## Enable and start the unit

The unit ships with the package; the merge does **not** enable it. Whether
and when to enable it is your decision:

```console
systemctl enable --now mcp-gentoo
```

The unit is ordered after `network-online.target` (`Wants=` + `After=`): the
server issues outbound fetches and may bind a non-loopback interface, so it
starts once the network is up. `network-online.target` requires a wait-online
service (systemd-networkd-wait-online, NetworkManager, …) — standard on
Gentoo.

## Verify it serves

```console
systemctl status mcp-gentoo
journalctl -u mcp-gentoo -n 20          # stderr logging lands in journald
curl -s http://127.0.0.1:1337/health    # the bare-success health probe, no auth
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:1337/mcp   # 401 without the bearer token
```

Expected: an active service, health returns success, and an unauthenticated
MCP request is rejected — the gate answers before anything else.

## Rotate the credential

Rotation is a file replacement plus a restart: run `mcp-gentoo-keygen` (it
generates a credential and saves it into the configuration), or write the new
value into `server.token` by hand, then `systemctl restart mcp-gentoo`. The
credential has no expiry, so replacement is the only revocation.

## Behind a reverse proxy

Whether a reverse proxy sits in front of the service is your decision; one
constraint must not be hidden: **a proxy serving a real hostname must
present a `Host` the server accepts.** For a specific-address bind, the
server's DNS-rebinding protection accepts `Host` values addressing the
configured bind address or loopback and refuses others with a `421` whose
reason appears only in the server log — a proxy passing the public
hostname through gets a `421` unless it rewrites `Host` to the bind
address. The `all`, `0.0.0.0`, `::`, and interface binds perform no
Host/Origin validation — for those, any `Host` is processed and the
bearer token is the gate. The allowlist (specific-address binds) is
derived from the bind address (`src/mcp_gentoo/server.py`), deliberately
not configuration keys. Read the [reverse-proxy section of
docs/deployment.md](docs/deployment.md#reverse-proxies) before pointing a
proxy at the service.

## Egress

The `fetch_url` tool makes the daemon issue outbound http, https, and ftp
requests. The project enforces one bound — the scheme allowlist, re-checked
at every redirect hop — and deliberately enforces no target policy: which
hosts may be fetched, and whether loopback, private-range, or cloud-metadata
addresses are reachable, is an administration decision. Enforce it where the
daemon sits — firewall egress rules, a network namespace, or a filtering
proxy. The `[fetch]` section tunes volume and freshness, not reach.

## Where to learn more

- [docs/deployment.md](docs/deployment.md) — the deployment artifacts and
  their semantics: configuration, credential, protected paths, read limits,
  fetch, egress, the unit, reverse proxies.
- [docs/logging.md](docs/logging.md) — the level from the `[logging]` config
  key, the five tiers, and per-call tracing.
- `README.md` — the tools catalog: what the server can do once it runs.
- ADRs in `docs/adr/` — 0001 (system Portage), 0018 (service logging),
  0013 (the unit's missing sandbox, interim guards), 0026 (the Gentoo
  packaging path).