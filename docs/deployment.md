# Deployment artifacts

The project ships deployment artifacts; it does not deploy. Nothing in the
repository or the `Makefile` mutates a host or decides how software is
installed. What ships lives under `deployment/`:

- `deployment/gentoo/` — the project's Gentoo overlay: `app-admin/mcp-gentoo`
  (the live ebuild `mcp-gentoo-9999.ebuild`, tracking the repository as its
  source) plus the three `dev-python` ebuilds the main tree lacks (`mcp`,
  `mcp-types`, `sse-starlette`); versioned ebuilds will join it with the
  release process. The systemd unit the ebuild installs lives at the
  package's `app-admin/mcp-gentoo/files/mcp-gentoo.service`. The installation
  path the overlay drives is documented in `INSTALL.md` at the repository
  root.
- `deployment/<tool>/` — configuration for any other deployment tool an
  administrator chooses, one subdirectory per tool.

The distinction that matters is **authorship versus execution**: the project
produces correct, current artifacts and states their constraints. It does not
decide how or whether an administrator deploys, and it ships no automation
that mutates a host.

## Configuration

Configuration is a single TOML file with two known locations:

| Environment | Path | Created by |
|---|---|---|
| development | `deployment/config.example.toml` (committed) | the repository |
| production | `/etc/portage/mcp-gentoo.toml` | the package's first install; otherwise the administrator |

Same keys, same shape, same loader. The deployed service fails to start when
its configuration file is absent — that structural guard is what keeps the
example (with its obviously non-secret placeholder credential) away from
production. The emerge path removes the manual step and keeps the guard: the
package's first install creates the file from the example and replaces the
placeholder credential with a freshly generated one (see `INSTALL.md`). Every
key is documented in `deployment/config.example.toml`.

### Credential

The production configuration file is owned by `root:root` (the service runs as
root and is the only reader that matters); `0600` is a reasonable mode — the
mode the package's first install gives it. It carries the bearer credential
under `server.token`.

The example's placeholder — `dev-placeholder-not-a-real-token` — **must be
replaced before deploying**. It is committed deliberately, it is not a
secret, and it must never reach production; the package's first install
enforces this at install time (its postinst replaces a placeholder
credential with a freshly generated one), and `make run` keeps working
because enforcing it in the loader would break development without an escape
hatch.

**Rotation** goes through `mcp-gentoo-keygen`, which generates a
cryptographically random credential and saves it into
`/etc/portage/mcp-gentoo.toml` — or the file `-C` names — after which the
restart applies it: `systemctl restart mcp-gentoo`. Replacing an existing
credential asks for confirmation on a terminal; `-f` replaces without asking
(the scripted form), and the development placeholder is replaced without
asking. The credential is never printed — it lands in the configuration file
only — and the utility refuses when the configuration file is missing rather
than creating it. The credential has no expiry, so there is no revocation
short of replacing it.

Note the scope of the venv constraint (see `README.md`): it is a
development-time concern only. When the package is installed by `emerge`, it
lands in the system site-packages that already hold `portage`, so no flag or
workaround belongs in the ebuild.

### Protected paths

The optional `[protected_paths]` section bounds what the filesystem mutation
tools may touch. `patterns` is an array of anchored, case-sensitive regular
expressions, compiled at startup — an entry that cannot compile, a wrong
type, or an over-long entry fails startup naming the entry. A pattern
protects the paths it fullmatches plus everything beneath them, so a
directory pattern protects its whole subtree.

The built-in minimum — `/boot`, `/etc/passwd`, `/etc/shadow`, `/etc/group`,
`/etc/gshadow` — is always in effect and configuration cannot remove it; the
effective set is the union of the minimum and the configured patterns.
Protection bounds mutations only: reads, listing, stat, and search work on
protected paths. The hard-coded rules on top — `/` is listing-only, the
server's own configuration file refuses delete and rename, and pseudo-
filesystem mutations are limited to kernel-tunable text files — are
documented with the `filesystem-protection` capability.

### Read limits

The optional `[read_limits]` section tunes the file tools' read bounds.
`range_scan_max_bytes` is the scan cap of `read_file`'s range mode: the
forward scan that locates `start_line` reads at most this many bytes, and a
range start beyond it refuses `file_too_large` — head and tail stay
available. The value is an integer count of bytes, at least 1; a wrong type
or a non-positive value fails startup naming the key. The default is
67108864 (64 MiB), generous because counting newlines is C-speed.

### Fetch

The optional `[fetch]` section tunes the `fetch_url` tool: `max_bytes` (the
transfer cap, 4 MiB by default), `timeout_seconds`, `max_redirects`,
`cache_ttl_seconds`, and `cache_max_bytes` (the in-memory cache of
converted text). Every key is a positive integer count; a wrong type or a
non-positive value fails startup naming the key. See
[URL fetch](url-fetch.md) for what each bound does.

### Egress

**The `fetch_url` tool makes the daemon issue outbound http, https, and ftp
requests.** The project enforces one bound — the scheme allowlist, re-checked
at every redirect hop — and deliberately enforces no target policy: which
hosts may be fetched, and whether loopback, private-range, or cloud-metadata
addresses are reachable from them, is an administration decision, not a
project one. An administrator who needs that boundary enforces it where the
daemon sits: firewall egress rules, a network namespace, or a proxy that
filters. The `[fetch]` section tunes volume and freshness, not reach.

### Data directory

**`[paths] data` names the daemon's persistent-state root** — default
`/var/lib/mcp-gentoo`. The session-history journal lives at
`<data>/history`: the durable audit trail of every host mutation, grouped
into sessions and annotated with the reasons for the changes
([Session history](session-history.md), ADR 0022). The daemon creates the
directory at startup, root-only (`0700`), and the directory joins the
protection model automatically: file-tool mutations under it refuse
`protected_path`, reads stay open, and configuration cannot remove the
protection — the journal cannot be rewritten through the tools that record
into it.

**The journal carries secrets-class data.** Records store tool parameters
and results as returned — an `edit_file` record carries the file content
the tool edited. The exposure class matches the debug log tier (see
[Logging](logging.md)): local, admin-owned, protected from the file tools,
and readable by anything that can read the filesystem as root. Keep the
directory root-owned, and treat it like the rest of the host's sensitive
state.

`MCP_GENTOO_DATA_DIR` overrides the configured value — the test-isolation
seam the suites use, mirroring the sync PID file's override. Pointing it
at a scratch directory changes nothing about production behavior.

## Systemd service

The unit ships at `deployment/gentoo/app-admin/mcp-gentoo/files/mcp-gentoo.service`;
the ebuild installs it to `/usr/lib/systemd/system/`. It runs as
root — Portage requires it, and the filesystem tools need root's full reach.
**The unit carries no sandbox**: the `ProtectSystem=strict` /
`ReadWritePaths` / `PrivateTmp` / capability restrictions recorded for
`mcp-server-base` are removed until the hardening pass re-establishes them
from observed usage
([ADR 0013](adr/0013-filesystem-sandbox-removal.md)). The interim guards
are the server's own: the protection model (the built-in minimum plus the
`[protected_paths]` configuration), the hard-coded rules for `/` and the
server's own configuration file, loopback-only binding, and the bearer
token. Every mutation is audited to journald — path, operation, outcome.

The unit carries no credential and no `EnvironmentFile=`: the single
configuration source is `/etc/portage/mcp-gentoo.toml`, which the server
reads itself and refuses to start without. The log level is a key in that
same file (`[logging] level`) — see [Logging](logging.md).

The unit is ordered after `network-online.target` (`Wants=` + `After=`): the
server issues outbound fetches and may bind a non-loopback interface, so it
starts once the network is up.

**Enabling the unit is the administrator's action.** The emerge path installs
the package and its unit; the merge does not enable the service. Whether and
when to enable it (`systemctl enable mcp-gentoo`) is the administrator's
decision. No target in this repository installs, enables, or writes anything
to `/etc/systemd/system/` — the project ships artifacts, it does not deploy.

## Package installation

The installation capability (ADR 0024) has three deployment facts the
administrator needs before enabling it:

**The daemon runs as root.** Merging packages rewrites the system, and the
build directories Portage leaves behind are `0700 portage:portage` — only
the root daemon can read them, which is what the build-diagnostics maps
(`package_install_work_files`, the `build-info` snapshot of
`package_ebuild`) report on. The systemd unit's user is the boundary; a
non-root deployment cannot install or map failed builds.

**The host's `EMERGE_DEFAULT_OPTS` must not enable emerge-level
parallelism.** The pre-launch gate refuses a real run with
`parallel_jobs_unsupported` when the option carries `--jobs=N` (N > 1) or
a bare `--jobs`/`-j` (unbounded): the service runs installs and updates
with a single build job, and it judges the host's policy rather than
overriding it. Remove the option or set `--jobs=1` in
`/etc/portage/make.conf` to use the installation tools; `MAKEOPTS` (compile
parallelism inside one package) is not affected.

**The run PID file lives beside the sync one** —
`/run/mcp-gentoo/install.pid` — so a restarted daemon detects an emerge
orphaned by a crash instead of starting a second run onto the same tree.
The directory must exist and be writable by the daemon's user (the unit's
`RuntimeDirectory=` or an equivalent tmpfiles rule covers both PID files).

## Reverse proxies

Whether a reverse proxy (nginx or anything else) sits in front of the service
is the administrator's decision. The constraint that must not be hidden:

**A proxy serving a real hostname requires that hostname to be named
explicitly in the server's transport security settings.** The out-of-the-box
posture is localhost-only (DNS-rebinding protection): it accepts requests
whose `Host` addresses localhost and refuses others with a `421` whose reason
appears only in the server log. The default does *not* work for a real
hostname — do not assume that it does. If you deploy behind a proxy, configure
transport security for your hostname and preserve the `Host` header in the
proxy configuration.

The transport security settings are **pinned in code**
(`src/mcp_gentoo/server.py`), deliberately not configuration keys: naming a
hostname is a code-level deployment decision, and the project will not turn
that decision into a config flag that can be flipped without thinking about
it. Read this section before pointing a proxy at the service — the `421` a
misconfigured deployment produces has its reason only in the server log.