# 0006. Static-token authorization, no scopes, and a sandboxed root service

The service manages packages as root, so the authorization decision is
load-bearing. Three related choices, one record (the full reasoning is in the
`mcp-server-base` change's design):

**Static bearer token.** One credential, compared in constant time against
each request's bearer token, held in the configuration file — not the
environment, not the unit file. *Alternatives rejected:* JWT with signature
verification (an issuer, key distribution, and expiry handling for a single
trusted client that has none of those problems); an embedded OAuth 2.1
authorization server (the SDK supports it and advises against it for new
servers); mTLS (disproportionate for a loopback service).

**No scopes.** `AuthSettings.required_scopes` stays unset: a valid token
grants the full API, read and write alike. Partitioning would add
configuration and failure modes with no caller to benefit, and would create
the illusion of a boundary that root privileges do not actually provide.

**Root service, sandboxed everywhere except Portage access.** Portage
requires root. The unit constrains everything else:
`ProtectSystem=strict` with read-write paths limited to the Portage state and
cache directories, `PrivateTmp`, and an empty capability bounding set. This
does not make the process unprivileged and does not claim to — it limits the
blast radius of a compromised dependency to the directories Portage needs.
*Alternative rejected:* a non-root service with a narrow sudoers rule — it
splits every Portage operation in two and still leaves the read path unable
to see what it needs.

Consequences, accepted and recorded: a single leaked credential is
root-level package control of the host with no interlock on destructive
operations, and there is no expiry — rotation is a file replacement plus a
restart. See `docs/access.md`.