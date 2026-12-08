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

Note the scope of the venv constraint (see `README.md`): it is a
development-time concern only. When the package is installed by `emerge`, it
lands in the system site-packages that already hold `portage`, so no flag or
workaround belongs in the ebuild.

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