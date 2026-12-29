# Deployment artifacts

The project ships deployment artifacts; it does not deploy. Nothing in the
repository or the `Makefile` mutates a host or decides how software is
installed. What ships lives under `deployment/`:

- `deployment/gentoo/` — the project's Gentoo overlay: `app-admin/mcp-gentoo`
  (the versioned ebuild for the current release, plus the live ebuild
  `mcp-gentoo-9999.ebuild` tracking the repository as opt-in bleeding-edge)
  and the three `dev-python` ebuilds the main tree lacks (`mcp`,
  `mcp-types`, `sse-starlette`). The systemd unit the ebuilds install lives
  at the package's `app-admin/mcp-gentoo/files/mcp-gentoo.service`. The
  installation path the overlay drives is documented in `INSTALL.md` at the
  repository root.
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

Same keys, same shape, same loader. **The configuration file is the single
source of the server's settings**
([ADR 0033](adr/0033-config-single-source-and-unit-notation.md)): every
section and key is required — a missing or unsupported section or key fails
startup naming it, and no code default is ever substituted for an absent
setting. The deployed service fails to start when its configuration file is
absent or incomplete — that structural guard is what keeps the example (with
its obviously non-secret placeholder credential) away from production. The
emerge path removes the manual step and keeps the guard: the package's first
install creates the file from the example and replaces the placeholder
credential with a freshly generated one (see `INSTALL.md`). Every supported
key appears in `deployment/config.example.toml` uncommented, valued, and
commented with what it controls, its unit, and its accepted range — and a
reconciliation test pins the loader's supported section/key set against the
example in both directions, so the two cannot drift.

### Value notation

Byte-count and time settings are readable at a glance:

- **Byte-count values** accept a plain integer (bytes) or a string carrying
  the case-sensitive suffix `k`, `M`, `G`, or `T` — 1024-based, the systemd
  and `du -h` precedent of SI letters with binary semantics, so `"8M"` is
  8388608 bytes.
- **Time values** accept a plain integer (seconds) or a string carrying the
  suffix `s`, `m`, `h`, `d`, `w`, or `y` (w = 7 days, y = 365 days —
  approximations: these are config windows, not calendar arithmetic).
- **Counters** accept plain integers only.
- A plain integer is always the key's canonical unit. The suffix family must
  match the key's type: a wrong-family, unknown, or wrongly-cased suffix
  fails startup naming the key.

One table-driven parser in the loader normalizes everything to plain
integers at load time — the runtime and the bridges never see a string.

### The complete surface

Every section and every key is required. Units and accepted ranges (the
shipped values live in `deployment/config.example.toml`, each key commented
with its meaning):

| Section | Key | Unit | Accepted range / values |
|---|---|---|---|
| `server` | `host` | bind selection | `localhost`, a specific IP address, `all`, `0.0.0.0`, `::`, or an interface name; scope ids and hostnames that name no interface refused |
| `server` | `port` | TCP port | 1–65535 |
| `server` | `token` | bearer credential | non-empty, no surrounding whitespace |
| `repositories` | `location` | absolute path | non-empty |
| `protected_paths` | `patterns` | regex array | non-empty strings, each within 256 characters |
| `protected_paths` | `descendant_report_limit` | count | 1 and up |
| `read_limits` | `range_scan_max_bytes` | bytes | 1 and up; `k`/`M`/`G`/`T` suffixes |
| `read_limits` | `full_read_max_bytes` | bytes | 1 and up; `k`/`M`/`G`/`T` suffixes |
| `read_limits` | `line_max_bytes` | bytes | 1 and up; `k`/`M`/`G`/`T` suffixes |
| `read_limits` | `mountinfo_max_bytes` | bytes | 1 and up; `k`/`M`/`G`/`T` suffixes |
| `read_limits` | `diff_max_lines` | lines | 1 and up |
| `read_limits` | `head_tail_lines` | lines | 1 and up |
| `read_limits` | `read_timeout_seconds` | seconds | 1 and up; time suffixes |
| `query` | `default_limit` | entries | 1 and up; no hard maximum |
| `search` | `max_stored_matches` | matches per job | 1 and up |
| `search` | `max_stored_errors` | errors per job | 1 and up |
| `search` | `max_match_lines_per_file` | lines per file | 1 and up |
| `search` | `max_tracked_jobs` | jobs | 1 and up |
| `fetch` | `max_bytes` | bytes | 1 and up; `k`/`M`/`G`/`T` suffixes |
| `fetch` | `timeout_seconds` | seconds | 1 and up; time suffixes |
| `fetch` | `max_redirects` | hops | 1 and up |
| `fetch` | `cache_ttl_seconds` | seconds | 1 and up; time suffixes |
| `fetch` | `cache_max_bytes` | bytes | 1 and up; `k`/`M`/`G`/`T` suffixes |
| `extraction` | `root` | absolute path | non-empty |
| `extraction` | `max_total_bytes` | bytes | 1 and up; `k`/`M`/`G`/`T` suffixes |
| `extraction` | `max_files` | files | 1 and up |
| `extraction` | `download_timeout_seconds` | seconds | 1 and up; time suffixes |
| `logging` | `level` | log level | `fatal`, `error`, `warning`, `info`, `debug` (case-insensitive) |
| `paths` | `data` | absolute path | non-empty |
| `news` | `language` | language tag | a single path component: non-empty, no `/`, not `.`-prefixed |
| `sessions` | `liveness_window_seconds` | seconds | 1 and up; time suffixes |
| `timeouts` | `host_info_command` | seconds | 1 and up; time suffixes |
| `timeouts` | `toolchain_activation` | seconds | 1 and up; time suffixes |
| `timeouts` | `profile_switch` | seconds | 1 and up; time suffixes |
| `timeouts` | `systemctl` | seconds | 1 and up; time suffixes |
| `timeouts` | `doc_convert` | seconds | 1 and up; time suffixes |
| `timeouts` | `netlink` | seconds | 1 and up; time suffixes |
| `timeouts` | `vcs_probe` | seconds | 1 and up; time suffixes |
| `timeouts` | `catalog` | seconds | 1 and up; time suffixes |

### Bind address

`server.host` names what the service binds — the full vocabulary lives in
the table above and in the commented
`deployment/config.example.toml`. Two things worth stating plainly
([ADR 0038](adr/0038-wildcard-bind-vocabulary.md)):

- **The Host/Origin posture splits by bind kind.** Specific-address binds
  keep the derived Host/Origin allowlist — the loopback defaults plus the
  configured address (see [Reverse proxies](#reverse-proxies)). The
  `all`, `0.0.0.0`, `::`, and interface binds run **without** Host/Origin
  filtering: no literal names the allowlist, so the bearer-token gate
  (`401` before any MCP processing) is their sole access control.
- **The address set is a startup snapshot.** An interface bind — and any
  bind to a dynamic address — captures the machine's addresses at
  startup: an address that expires or rotates (a DHCP lease, a SLAAC
  privacy address) stops receiving new connections until the service
  restarts.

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

The `[protected_paths]` section bounds what the filesystem mutation
tools may touch. `patterns` is an array of anchored, case-sensitive regular
expressions, compiled at startup — an entry that cannot compile, a wrong
type, or an over-long entry fails startup naming the entry. A pattern
protects the paths it fullmatches plus everything beneath them, so a
directory pattern protects its whole subtree. `descendant_report_limit` is
how many protected descendants a refusal names before the report truncates
(the scan stops at that many violations; the reason says more may exist).

The built-in minimum — `/boot`, `/etc/passwd`, `/etc/shadow`, `/etc/group`,
`/etc/gshadow` — is always in effect and configuration cannot remove it; the
effective set is the union of the minimum and the configured patterns.
Protection bounds mutations only: reads, listing, stat, and search work on
protected paths. The hard-coded rules on top — `/` is listing-only, the
server's own configuration file refuses delete and rename, and pseudo-
filesystem mutations are limited to kernel-tunable text files — are
documented with the `filesystem-protection` capability.

### Read limits

The `[read_limits]` section tunes the file tools' read bounds — all seven
keys required. `range_scan_max_bytes` is the scan cap of `read_file`'s range
mode: the forward scan that locates `start_line` reads at most this many
bytes, and a range start beyond it refuses `file_too_large` — head and tail
stay available. `full_read_max_bytes` is the size above which a full read
refuses `file_too_large` (head, tail, and range stay available for larger
files); `line_max_bytes` truncates over-long returned lines;
`mountinfo_max_bytes` caps the `list_mounts` mount-table read;
`diff_max_lines` caps the `edit_file` diff; `head_tail_lines` is the
server-configured line count the head and tail modes serve when the caller
names no `lines`; and `read_timeout_seconds` bounds each wait for data, so
a blocking pseudo-file surfaces `read_timeout` instead of hanging. The byte
caps and the timeout accept unit suffixes; the line counts are plain
integers; a wrong type or an out-of-range value fails startup naming the key.

### Fetch

The `[fetch]` section tunes the `fetch_url` tool: `max_bytes` (the transfer
cap, counted on decoded bytes before any conversion), `timeout_seconds`
(the per-operation socket timeout), `max_redirects` (the hop cap — every hop
re-checks the scheme allowlist), `cache_ttl_seconds` (the freshness bound of
the in-memory cache of converted text), and `cache_max_bytes` (the cache's
total size bound). The byte caps accept the `k`/`M`/`G`/`T` suffix notation
and the time keys the time notation; every key is required and positive —
a wrong type or an out-of-range value fails startup naming the key. See
[URL fetch](url-fetch.md) for what each bound does.

### Timeouts

The `[timeouts]` section gathers the cross-domain timeouts — the family a
slow host is most likely to tune — in seconds (the section-level unit, so
the key names carry none): `host_info_command` (the external-command budget
of the host-information probes, the ADR 0012 budget),
`toolchain_activation`, `profile_switch`, `systemctl` (the read-only
systemd queries, ADR 0012), `doc_convert` (the HTML-to-text conversion
chain), `netlink` (the host-information network queries), `vcs_probe` (the
repository URI probe), and `catalog` (the Gentoo catalog fetch). Plain
integers or time-suffixed strings, all positive; a wrong type or an
out-of-range value fails startup naming the key.

### The tool-tuning sections

Four smaller sections tune single behaviors. `[query] default_limit` is the
default page size every paginating tool carries when the caller names no
`limit` — a deliberate measured value (the archived `tune-default-page-size`
change lowered it from 512 on LLM-context measurements); the tool schemas
report `limit` as optional with the server-configured default, and every
paginated response echoes the effective value. `[search]` caps the
background search: `max_stored_matches` and `max_stored_errors` per job
(a job past a cap reports truncation, not silence — the totals always tell
the truth), `max_match_lines_per_file`, and `max_tracked_jobs` (the registry
size; the oldest completed job is evicted beyond it). `[news] language` is
the item language `read_news` serves when the caller names none — the
English fallback when an item does not ship the language is unchanged.
`[sessions] liveness_window_seconds` is how long a session lives past the
modification of its newest file; after the window an unclosed session is
lapsed and mutations refuse `no_active_session` until `start_session` opens
a new one. `[extraction]` bounds `extract_package_source`: the absolute
scratch `root` extractions land under (the shipped `/tmp/mcp-gentoo` is
cleared on reboot, so the cleanup obligation the tool reports needs no
sweeper — on a tmpfs host where extraction RAM matters, point it at disk),
the per-call `max_total_bytes` and `max_files`, and the
`download_timeout_seconds` of the `emerge --fetchonly` download for missing
distfiles.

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

**`[paths] data` names the daemon's persistent-state root** — required; the
shipped value is `/var/lib/mcp-gentoo`. The session-history journal lives at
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

### Documented exceptions

A few values deliberately live outside the file (ADR 0033): the bootstrap
log level (it runs before the file is read), the configuration file's own
path, the obviously-non-secret development placeholder credential, the
security skeleton (the built-in protection minimum, the pattern length cap,
the journal's file modes), and the five `MCP_GENTOO_*` environment seams
with their fallbacks — `MCP_GENTOO_REPOS_BASE` (the entry point bridges the
configured repository base into it), `MCP_GENTOO_DATA_DIR` (the override
above), `MCP_GENTOO_PORTAGE_CONFIG_ROOT` (the Portage config root for the
facade's test isolation), and the two PID files
(`MCP_GENTOO_SYNC_PID_FILE`, `MCP_GENTOO_INSTALL_PID_FILE`). These are the
test-isolation backbone and the forced bootstrap exceptions — few, unlikely
to change, and documented rather than configurable.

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
server's own configuration file, the bind-address validation, and the
bearer token. Every mutation is audited to journald — path, operation, outcome.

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

**A controlled stop interrupts the tracked runs; a crash still orphans**
([ADR 0039](adr/0039-interrupt-runs-on-shutdown.md)). `systemctl stop` (or
`restart`) with a run in flight does not wait for it: the shutdown interrupt
finalizes the run's journal record with the `interrupted` result, writes the
interruption pointer (`<data>/interrupted-runs.json`), and kills the run's
whole process group with a bounded SIGTERM → grace → SIGKILL sequence before
the process exits — the stop grows by the kill grace at most, far under
systemd's 90 s `TimeoutStopSec`. After the restart the status tools report
`interrupted` until a new run supersedes it. A daemon that dies without
running the interrupt (SIGKILL, power loss) keeps the crash path: the PID
file names the live orphan and the journal record stays unfinished. The
unit itself is unchanged — the default `KillMode=control-group` converges
with the hook's kill (the stop SIGTERMs the cgroup and waits for it to
empty; the hook's SIGKILL guarantees it empties at once).

## Reverse proxies

Whether a reverse proxy (nginx or anything else) sits in front of the service
is the administrator's decision. The constraint that must not be hidden:

**A proxy serving a real hostname must present a `Host` the server
accepts.** For a specific-address bind, the server's DNS-rebinding
protection accepts requests whose `Host` addresses the configured bind
address (`server.host`) or a loopback address, and refuses others with a
`421` whose reason appears only in the server log. A proxy that passes
`Host: real.example.com` through therefore gets a `421` — configure the
proxy to rewrite the `Host` header to the bind address (or loopback)
before forwarding. The `all`, `0.0.0.0`, `::`, and interface binds perform
no Host/Origin validation
([ADR 0038](adr/0038-wildcard-bind-vocabulary.md)) — for those, any `Host`
is processed and the bearer token is the gate.

The allowlist (specific-address binds) is **derived from the bind address**
(`src/mcp_gentoo/server.py`), deliberately not configuration keys: it is
computed from the configured `server.host` plus the loopback defaults, so
it cannot contradict the bind. Read this section before pointing a proxy at
the service — the `421` a misconfigured deployment produces has its reason
only in the server log.