# Installing mcp-gentoo in production

A step-by-step production-installation guide for a Gentoo host. The project
ships deployment artifacts — the service unit and the fully documented
example configuration — and **does not deploy**: nothing here is automated,
and every action below is the administrator's. The artifact reference
(credential handling, protected paths, read limits, fetch bounds, egress,
reverse proxies) is [docs/deployment.md](docs/deployment.md); this guide is
the procedure.

The service is a root daemon serving MCP over Streamable HTTP with a
bearer-token gate, bound to loopback by default, configured by a single TOML
file. All of its logging goes to stderr and journald collects it
([ADR 0002](docs/adr/0002-stderr-only-logging.md)).

## What you need

| Requirement | Why |
|---|---|
| A Gentoo host | The server imports the system `portage` Python library; a PyPI-installed copy resolves its data paths inside a virtualenv where nothing exists ([ADR 0001](docs/adr/0001-portage-system-site-packages.md)). |
| An interpreter ≥ 3.12 that imports the system `portage` | The server runs on it; `pyproject.toml` requires Python ≥ 3.12, and Portage's library lives in the system site-packages of the Portage python. Verify: `python3 -c "import portage; print(portage.__file__)"` prints a path under `/usr/lib`. |
| systemd | The shipped unit is `deployment/gentoo/files/mcp-gentoo.service`. |
| root for the service | Portage requires root, and the filesystem tools need root's full reach — the unit runs as root, without a sandbox ([ADR 0013](docs/adr/0013-filesystem-sandbox-removal.md)). The interim guards are the server's own: the protection model, the hard-coded rules, loopback-only binding, the bearer token. |
| `uv` (or any Python ≥ 3.12 with `venv` + `pip`) | Builds the package and installs it for the interim path below. |

## Install the package — interim path

> **Planned: the emerge path.** `deployment/gentoo/` is the Gentoo
> packaging directory and will hold `mcp-gentoo-9999.ebuild` (a live ebuild
> tracking the repository) plus a `mcp-gentoo-<version>.ebuild` per release;
> `make release` is a failing placeholder until the release process is
> defined. **No ebuild exists in the repository yet.** When one lands, this
> section is replaced by the emerge path — the change that defines the
> release process owns that update. Until then, install from a repository
> build.

1. **Build the wheel** (on the host or anywhere with the repository and
   `uv`):

   ```console
   uv build
   # dist/mcp_gentoo-<version>-py3-none-any.whl (+ sdist);
   # the version comes from src/mcp_gentoo/__init__.py
   ```

2. **Install into a dedicated environment that sees the system `portage`**
   — the same `--system-site-packages` pattern the repository's own
   `make install` uses, for the same reason ([ADR 0001](docs/adr/0001-portage-system-site-packages.md)):

   ```console
   uv venv --system-site-packages /opt/mcp-gentoo
   uv pip install --python /opt/mcp-gentoo/bin/python dist/mcp_gentoo-*.whl
   ```

   Any pip-based equivalent works (`python3 -m venv --system-site-packages`
   followed by that venv's `pip install`). Installing system-wide into the
   interpreter whose scripts directory is `/usr/bin` also works and needs no
   step-4 adjustment.

3. **Verify the installation:**

   ```console
   /opt/mcp-gentoo/bin/python -c "import portage, mcp_gentoo; print(portage.__file__, mcp_gentoo.__version__)"
   /opt/mcp-gentoo/bin/mcp-gentoo-server --help
   ```

   Expected: the `portage` path under `/usr/lib`, the package version, and
   help text showing the default configuration path
   `/etc/portage/mcp-gentoo.toml`.

4. **Point the unit's `ExecStart` at the entry point.** The shipped unit
   expects `/usr/bin/mcp-gentoo-server`; with the environment above the
   entry point is `/opt/mcp-gentoo/bin/mcp-gentoo-server`. A systemd drop-in
   reconciles the two (the same mechanism `docs/logging.md` uses for the log
   level):

   ```console
   systemctl edit mcp-gentoo
   ```

   ```ini
   [Service]
   ExecStart=
   ExecStart=/opt/mcp-gentoo/bin/mcp-gentoo-server
   ```

   The empty `ExecStart=` clears the shipped one before the override. If you
   installed system-wide so the script lands in `/usr/bin`, skip this step.

## Configure the service

The configuration is a single TOML file at **`/etc/portage/mcp-gentoo.toml`**,
created by the administrator, outside the repository — secrets never live in
the repository. The server **fails to start when the file is absent** — that
structural guard is what keeps the committed example (with its obviously
non-secret placeholder credential) away from production.

1. Create the file, owned by `root:root`, mode `0600`.
2. Start from the documented example: every key the server understands is
   documented, in comments, in `deployment/config.example.toml` — same keys,
   same shape, same loader in both environments.
3. **Replace the placeholder credential.** `server.token` must carry a real
   bearer credential; the committed `dev-placeholder-not-a-real-token` must
   never reach production. There is no default credential — startup fails
   loudly when the file or its token is missing or unsafe.
4. A minimal production configuration:

   ```toml
   [server]
   host = "127.0.0.1"   # keep loopback unless you know what you are doing
   port = 1337
   token = "<a real credential>"
   ```

The optional sections — `[repositories]` (where added repositories land),
`[protected_paths]` (extra filesystem-protection patterns), `[read_limits]`
(the range-mode scan cap), `[fetch]` (bounds for `fetch_url`), `[extraction]`
(bounds for `extract_package_source`) — are all documented in the example
file and in [docs/deployment.md](docs/deployment.md). A wrong-typed or
invalid value in any of them fails startup naming the key.

The log level **is** a configuration key: `[logging] level` in that same file,
one of `fatal` / `error` / `warning` / `info` / `debug` (default `info`) — see
[docs/logging.md](docs/logging.md).

## Install and start the unit

```console
install -Dm644 deployment/gentoo/files/mcp-gentoo.service \
    /etc/systemd/system/mcp-gentoo.service
# the ExecStart drop-in from the previous section, if you need it
systemctl daemon-reload
systemctl enable --now mcp-gentoo    # boot-enablement is your decision
```

The unit runs as root with `Restart=on-failure` (5-second backoff), carries
no credential and no `EnvironmentFile=` — the single configuration source is
the TOML file the server reads itself.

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

Rotation is a file replacement plus a restart: write a new credential to
`/etc/portage/mcp-gentoo.toml`, then `systemctl restart mcp-gentoo`. The
credential has no expiry, so replacement is the only revocation.

## Behind a reverse proxy

Whether a reverse proxy sits in front of the service is your decision; one
constraint must not be hidden: **a proxy serving a real hostname requires
that hostname to be named explicitly in the server's transport-security
settings.** The out-of-the-box posture is localhost-only
(DNS-rebinding protection): it accepts `Host: localhost` and refuses others
with a `421` whose reason appears only in the server log. The settings are
pinned in code (`src/mcp_gentoo/server.py`), deliberately not configuration
keys. Read the [reverse-proxy section of
docs/deployment.md](docs/deployment.md#reverse-proxies) before pointing a
proxy at the service, and preserve the `Host` header.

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
  0013 (the unit's missing sandbox, interim guards).