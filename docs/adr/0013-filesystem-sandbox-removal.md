# 0013. Filesystem tools: the unit sandbox is removed

The `add-filesystem-tools` change adds a tool surface that by design touches
the whole filesystem — editing `/etc/portage`, chown and chmod on arbitrary
paths, creating and deleting wherever the protection model allows. The
shipped systemd unit's sandbox makes most of those operations impossible:
`ProtectSystem=strict` with read-write paths limited to the Portage state
directories fails every other write with EROFS, and the empty capability
bounding set fails chown with EPERM. **The sandbox is therefore removed
entirely** — `ProtectSystem`, `ReadWritePaths`, `PrivateTmp`, and
`CapabilityBoundingSet` are gone, and the unit runs as an unrestricted root
daemon. This reverses the sandbox decision recorded for `mcp-server-base`
(design decision 6), which limited the blast radius of a compromised
dependency; the filesystem tools widen the surface that legitimately needs
write access.

The evidence for the sequence: the tools must be able to do what they need
now, and exact restrictions are better derived from observed usage than
guessed up front. A guess wrong in either direction is expensive — too loose
and the hardening never lands, too strict and the tools fail on legitimate
targets with confusing errno statuses.

**Interim guards**, in place until the hardening pass:

- The protection model: the built-in minimum (`/boot`, `/etc/passwd`,
  `/etc/shadow`, `/etc/group`, `/etc/gshadow`) unioned with the
  `[protected_paths]` configuration; mutations of protected paths refuse,
  reads never restrict.
- The hard-coded rules: `/` is listing-only; the server's own configuration
  file refuses delete and rename; mutations under `/proc`, `/sys`, and
  `/dev` are limited to regular text files under `/proc/sys/` and `/sys/`;
  special files refuse mutations and content reads.
- Loopback-only binding and the bearer token — the authorization posture is
  untouched by this decision.
- Mutation auditing to journald: every mutation logs path, operation, and
  outcome (ADR 0002 mechanism).

**Hardening plan**: once the tool surface is complete and observed in
production, re-establish restrictions from actual usage — `ProtectSystem`
with `ReadWritePaths` limited to the paths the tools genuinely touch, a
capability bounding set holding only what chown and chmod need (the
previous unit's record: chown requires `CAP_CHOWN` and `CAP_FOWNER`), and a
decision on `PrivateTmp`. The procfs facts the write paths rest on were
verified on the target host during this change: rename-over fails with
EXDEV, in-place sysctl writes succeed, `/proc/kmsg` reads block, and
sysctl files report `st_size = 0`. The hardening is a follow-up change, not
part of this one; until it lands, `docs/deployment.md` states the
unrestricted posture plainly.

Rejected alternatives: **keeping a minimal sandbox extended per host** —
the surface is wider than any single host's needs today (the whole
filesystem minus the protection model), and per-tool scoping guessed before
usage observation would fail legitimate operations on some hosts and pass
on others, which is worse than one plainly documented posture; **deferring
the filesystem tools until the hardening is designed** — the restrictions
can only be derived from the surface actually used, so the surface must
exist first; that is the whole point of the sequence.