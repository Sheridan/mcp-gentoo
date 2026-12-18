# Package history

The host's package-event timeline — when packages were installed, updated,
and removed — read from the emerge log, the only record of what happened to
packages on this host over time (the vdb carries the current state only,
and Portage exposes no history API). `package_install_history` answers
"when was this package installed or updated, and did any attempt fail?";
`package_uninstall_history` answers "when was it removed, and did any
removal fail?". Both tools are reads — no session, no journal record, no
host change — and each call is a fresh point-in-time scan of the current
log file. The formal requirements live in the `package-history` capability
spec; the shared conventions live in [Query
conventions](query-conventions.md). The marker taxonomy was verified
against the Portage 3.x source and a live log spanning March 2022 →
December 2026 — concurrent runs, retry chains, and both marker generations
included.

## `package_install_history`

| Argument | Meaning |
|---|---|
| `package` | A package atom in the query-conventions grammar — only that package's events. Omitted: the full history for every package. Slot and USE suffixes are accepted and ignored when matching (log CPVs carry no slot). |
| `offset`, `limit` | Pagination — the newest-first page offset and size (default 512, at least 1). |
| `since`, `until` | Inclusive ISO-8601 window bounds — only events at or between them are reported. A timestamp without a UTC offset is read as host-local time; a date-only value is that day's midnight in the host's local time zone. Omitted: that side unbounded. |
| `last` | A relative window ending now — a positive integer with a lowercase unit suffix (`s`, `m`, `h`, `d`, e.g. `7d`); its lower bound resolves to the moment of the call minus the duration. Combines with `until` but not with `since`. |

The log path comes from the Portage `EMERGE_LOG_DIR` setting (default
`<BROOT>/var/log`), resolved through the settings — never a hardcoded path.
Only the current log file is read.

What comes back:

| Key | Meaning |
|---|---|
| `source` | The log path the call read. |
| `package` | The atom, or `null` for the full history. |
| `total` | All matching entries inside the window — successes and failures alike. |
| `entries` | The page, newest first — each with `time` (host-local ISO-8601 with offset) and `cpv`, and `failed` only on failed entries. |
| `offset`, `limit` | The page window. |
| `window` | The time bounds actually applied — `since` and `until`, each a host-local ISO-8601 string with offset or `null` for an unbounded side. A `last` query reports the resolved cut its entries were made at. |

### What `failed` means here

Every merge the log saw through — a `::: completed emerge` line — is a
success entry. Every merge start the log never saw through is an entry with
`failed: true` at its start time. The log records no build-failure reason:
Portage writes the failure message to the console only. So `failed` states
the fact — no completion recorded — and not a guessed cause: a failed build
and an interrupted run (a cancelled install, a reboot) look alike in the
log, and the tool does not pretend to tell them apart.

Pairing is by CPV stack — a start pushes, a completion pops — so concurrent
emerge runs interleaving their lines, and retries across time, resolve
correctly. A completion whose start is gone (a rotated log head) still
counts; lines matching no known marker are skipped.

## `package_uninstall_history`

The same arguments and the same response shape; the timeline is the unmerge
events.

### What `failed` means here

`>>> unmerge success:` lines are success entries; the log's explicit
`!!! unmerge FAILURE:` lines are entries with `failed: true` — exact, no
inference. An unmerge start carrying neither marker (an interrupted unmerge)
is not reported. Most unmerges are replacements: an update unmerges the old
version before merging the new one — those are removal facts too.

## Not-ok answers

They follow the query conventions: `invalid_atom` with a reason;
`invalid_page` — the pagination arguments (`offset`, `limit`) outside the
query-conventions domain — with a reason naming the offending argument and
its value;
`invalid_time` — a `since`/`until`/`last` the tool cannot honor (an
unparseable bound, a malformed duration, a window that ends before it
starts, `since` combined with `last`, or a resolved bound outside the
range expressible as an ISO-8601 timestamp — years 1 to 9999) — with a reason
naming the accepted grammar; and `log_unavailable` — the log absent or
unreadable — with a reason naming the path. An existing but empty log is
`ok` with zero entries: no history and no log are different answers, and
the response never confuses them.

## Limits, documented

- **Current file only.** Rotation (`emerge.log.1`, `.gz`) is out of scope;
  `source` names exactly what was read.
- **Snapshot semantics.** Each call reflects the log as of that call; a
  merge in progress reads as `failed: true` until its completion line
  lands — call again after the run finishes.
- **A date-only `until` excludes that day.** `until` is inclusive, but a
  date-only value is that day's midnight in the host's local time zone — the start of the day — so
  `until=2026-01-15` stops at the beginning of the 15th and the day itself
  is out. Pass the next day's bound (`until=2026-01-16`) for the whole day.
- **Window membership follows the entry's own recorded time.** An entry is
  in the window only when the time it records — a failed merge's start — is
  within the bounds, so a failed merge that started before the window is not
  reported even if the run continued into it.
- **History is emerge's history.** Installs done outside emerge are not
  recorded — as anywhere on Gentoo; genlop and qlop read the same log.
- **The tree is irrelevant.** History entries for packages no repository
  carries still report — matching goes through Portage's atom machinery,
  not a tree query.
- **Both marker generations parse.** The 2.x start form (`>>> Emerging`)
  and the 3.x form (`>>> emerge`); the completion and unmerge markers are
  format-stable across the generations.