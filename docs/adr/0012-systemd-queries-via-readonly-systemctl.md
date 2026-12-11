# 0012. Systemd state queries via a read-only `systemctl` subprocess

The `package-files` capability needs to know which user a package's services
run as: files owned by the service user are the strongest signal that a file
appeared while the package was running, and `User=` template specifiers
(`User=c-%i`) resolve only against concrete unit instances. That state lives
in systemd, and this ADR records how the daemon reaches it.

**The query is `systemctl show` through an injectable spawner, read-only.**
For each unit template `<prefix>@.service` found in a package's `CONTENTS`,
the adapter runs `systemctl show '<prefix>@*' --property=Id
--property=ActiveState --property=UnitFileState` — fixed argv, no shell,
one element per argument — with a 10-second timeout. The spawner is a
module-level `_spawn` the unit suite replaces, exactly the `repo_sync`
pattern (ADR 0010): tests never need systemd. Only `show` is ever called —
no `start`, `stop`, `enable`, or `daemon-reload`; the tool stays on the read
side of the ADR 0007 split.

**A subprocess, because no API exists and the alternatives are worse.** No
Python binding for systemd unit state is present in the project venv
(verified), so the foundation's API-first preference (design decision 13)
has nothing to prefer here. The two filesystem alternatives were measured
and rejected: `*.wants/` symlink inspection sees only enabled units and
misses running-but-disabled ones, and the cgroup layout for template
instances is version-sensitive — current systemd files them under
per-template slices (`system-ly.slice/ly@tty11.service`, verified on the
target host) rather than directly under `system.slice` (trap 23).
`systemctl show` is authoritative across both layouts and answers running
and enabled state in one call.

**Every failure degrades one contribution, never the call.** Missing
binary, non-zero exit, timeout, or unparseable output removes that template's
users from the resolution and appends a warning to the result; the remaining
sources (explicit parameter, plain `User=` values, `acct-user` dependencies
and naming convention) carry on, and the spec's graceful-degradation
requirement is what the warning reports. A container or host without systemd
is therefore a supported deployment, not a failure mode.

**Consequences.** The daemon gains an external command boundary beyond
`emerge`; a systemd upgrade that changes `show` output would surface as
degraded warnings rather than errors, because the parse is key=value
tolerant. The boundary is recorded here, per foundation design decision 13's
own guidance that a new external boundary gets its own ADR rather than a
silent deviation.