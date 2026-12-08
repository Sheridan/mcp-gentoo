# Deployment artifacts

The project ships deployment artifacts; it does not deploy. Nothing in the
repository or the `Makefile` mutates a host or decides how software is
installed. What ships lives under `deployment/`:

- `deployment/gentoo/` — the Gentoo packaging. `mcp-gentoo-9999.ebuild` tracks
  the repository as a live ebuild; `mcp-gentoo-<version>.ebuild` is produced
  for each release. Supporting files the ebuild installs — the systemd unit,
  the example configuration — live in that directory's `files/` subdirectory,
  the conventional location for an ebuild's file installs.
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
| production | `/etc/portage/mcp-gentoo.toml` | the administrator |

Same keys, same shape, same loader. The deployed service fails to start when
its configuration file is absent — that structural guard is what keeps the
example (with its obviously non-secret placeholder credential) away from
production. Every key is documented in `deployment/config.example.toml`.

### Credential

The production configuration file is created by the administrator, outside
the repository, and should be owned by `root:root` (the service runs as root
and is the only reader that matters); `0600` is a reasonable mode. It carries
the bearer credential under `server.token`.

The example's placeholder — `dev-placeholder-not-a-real-token` — **must be
replaced before deploying**. It is committed deliberately, it is not a
secret, and it must never reach production; the project documents this
rather than enforcing it, because enforcing it would break `make run`
without an escape hatch, and the exposure is local to an operator who chose
to copy the example into place.

**Rotation** is a file replacement plus a restart: write a new credential to
`/etc/portage/mcp-gentoo.toml`, then `systemctl restart mcp-gentoo`. The
credential has no expiry, so there is no revocation short of replacing it.

Note the scope of the venv constraint (see `README.md`): it is a
development-time concern only. When the package is installed by `emerge`, it
lands in the system site-packages that already hold `portage`, so no flag or
workaround belongs in the ebuild.

## Systemd service

The unit ships at `deployment/gentoo/files/mcp-gentoo.service`. It runs as
root — Portage requires it — and is sandboxed everywhere except Portage
access: `ProtectSystem=strict` with read-write paths limited to the Portage
state and cache directories (`/var/db/pkg`, `/var/db/repos`), `PrivateTmp`,
and an empty capability bounding set. The shipped set supports read-only
operation; a host that runs write operations (`emerge` fetch, build, merge)
extends it as a deliberate deployment decision — adding the host's `DISTDIR`
and `PORTAGE_TMPDIR` to the read-write paths, and granting the capabilities
Portage's default `userpriv`/`usersandbox` features need (`CAP_SETUID`,
`CAP_SETGID`, `CAP_DAC_OVERRIDE`, `CAP_CHOWN`, `CAP_FOWNER`, `CAP_SYS_ADMIN`),
since an empty bounding set makes those privilege transitions fail.

The unit carries no credential and no `EnvironmentFile=`: the single
configuration source is `/etc/portage/mcp-gentoo.toml`, which the server
reads itself and refuses to start without. The log level, when non-default,
is set through a systemd drop-in (`systemctl edit mcp-gentoo`) — see
[Logging](logging.md).

**Installing and enabling the unit is the administrator's action, performed
through the ebuild.** `emerge` installs the package and its unit; whether and
when to enable it (`systemctl enable mcp-gentoo`) is the administrator's
decision. No target in this repository installs, enables, or writes anything
to `/etc/systemd/system/` — the project ships artifacts, it does not deploy.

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