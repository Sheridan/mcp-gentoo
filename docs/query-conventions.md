# Query conventions

The conventions every mcp-gentoo tool follows for its parameters and its
results. They exist so that a client learns one grammar once and applies
it everywhere: the same atom parameter behaves the same in every tool,
the same pagination contract pages every unbounded list, and every
invalid input gets the same kind of structured answer. The formal
requirements live in the `query-conventions` capability spec; the tools
that consume them are documented in
[Package inspection](package-inspection.md),
[Package dependencies](package-dependencies.md), and
[USE flags](use-flags.md).

## Package-atom parameters

A package-atom parameter accepts exactly the atom forms Portage itself
validates:

| Form | Example | Accepted |
|---|---|---|
| `category/package` | `dev-libs/libbsd` | yes |
| `=category/package-version` | `=dev-libs/libbsd-0.11.8` | yes |
| Version glob after a digit | `=dev-libs/libbsd-0.11*` | yes |
| Operator forms | `>=dev-libs/libbsd-0.7`, `<=…`, `~…` | yes |
| Slot suffix | `dev-libs/libbsd:0` | yes |
| USE-dependency suffix | `sys-apps/portage[test]` | yes |
| Name glob | `dev-libs/*` | **no** — `invalid_atom` |
| Bare category | `dev-libs` | **no** — `invalid_atom` |

The rejected forms fail loudly with `invalid_atom` and a `reason` — they
are never silently widened into "everything" or "nothing". Validation
goes through Portage's atom parser, not its matcher: the matcher would
accept a bare category and silently match nothing, which is a worse
answer than a rejection (see
[Portage API traps](portage-api-traps.md), trap 11).

The general grammar governs every tool with a package-atom parameter —
including `inspect_package` and the `get_*_dependencies` tools: each
validates the atom through Portage's parser and reports a rejected form
as `invalid_atom` with a reason, never silently widened.

## Search strings

A search-string parameter (a `pattern`) is a **case-sensitive regular
expression** with **search semantics**: an unanchored substring match,
the Python `re.search` behaviour. `python` matches
`python_targets_python3_13`; `PYTHON` matches nothing in that set. A
pattern that cannot compile is reported as `invalid_pattern` with the
compiler's message in the `reason` — it never reaches the scan.

## USE-flag names

A USE-flag parameter accepts names matching the PMS flag grammar:
letters, digits, and the characters `+`, `_`, `@`, `-`. A name
violating the grammar is reported as `invalid_flag` with a `reason`.

## Omitted filters yield the full set

A filter parameter the caller omits yields the complete result set for
the named subject — no implicit filtering, sampling, or recency bias.
`list_use_flags()` with no pattern lists every flag;
`find_packages_using_use_flag("ssl")` with no atom filter scans the
whole tree.

## Argument misuse refuses with a status

A tool refuses an argument it cannot honor — a value outside an accepted
domain, a combination of mutually exclusive parameters — by returning a
failure status and a human- and LLM-readable `reason` in its ordinary
result, never by raising an exception. A refused call performs no work.
This is one shared convention, defined here and not restated per tool —
the sync-guard pattern below.

Two argument domains are shared by many tools and carry one status each:

| Domain | Parameters | Accepted | Refusal |
|---|---|---|---|
| Pagination | `offset`, `limit` | `offset` at least 0, `limit` at least 1 | `invalid_page` |
| Read window | `mode`, `lines`, `start_line` | `mode` one of `full`, `head`, `tail`, `range`; `lines` at least 1; `start_line` required in range mode and at least 1, refused with any other mode | `invalid_chunk` |

The reason names the offending argument and echoes the received value —
tool output hides nothing. A tool whose own status set carries a domain's
vocabulary keeps it there: the filesystem tools' `invalid_kind` and
`invalid_payload` ([Filesystem tools](filesystem-tools.md)), the profile
tools' `invalid_profile` ([Profiles](profiles.md)).

The residual `is_error` surface is bounded to what no tool controls: an
argument whose JSON *type* fails the tool's input schema is reported as an
`is_error` result carrying the schema message — the SDK's schema
validation, before the handler runs — and an unexpected server fault
surfaces as an error and is logged, never masquerading as a status
refusal. Caller-controllable value misuse is the only misuse channel that
carries a status.

## Pagination

A tool whose result list is unbounded paginates it:

| Parameter | Meaning |
|---|---|
| `offset` | How many entries to skip. At least 0; a negative value refuses `invalid_page`, never a silent repair. |
| `limit` | The page size. At least 1 — a value below 1 refuses `invalid_page`; a call without `limit` carries the server-configured default page size (**64** in the shipped configuration); no hard maximum — the response size is the caller's choice. |
| `total` | In every response: how many entries match in total. |

Results are sorted deterministically, so pages are stable for an
unchanged tree and every entry is reachable by advancing the `offset`.
Each page reflects the tree **as of its own call** — there is no
cross-page snapshot guarantee, and a tree sync between calls can shift
entries. Truncation exists only through pagination: a response never
silently drops entries (see *Nothing hidden* below).

## Progress notifications

A tool whose execution may take a long time emits **progress
notifications** when the request carries a progress token — the client
mechanism for asking "tell me while you work". A client that carries no
token gets the ordinary result: the reporting is a no-op, and the
response is identical.

## Nothing hidden

Tool output surfaces what it could not read and where its data came
from: unreadable packages appear in an explicit `unreadable` section
with a reason; description tiers identify their source repository;
failure statuses carry a human- and LLM-readable `reason`; and large
results paginate with a `total` instead of being capped silently. A
partial answer always says so.

## Status responses carry the observation time

A status tool — one that reports the current or most recent state of a
background run — carries `observed_at` in **every** response: the
server's wall clock at the moment the response was produced, rendered
as host-local ISO-8601 with its UTC offset (the project's timestamp
convention, ADR 0031). The five status tools are `install_status`,
`uninstall_status`, `depclean_status`, `sync_status`, and
`search_status`; the field rides every state they report — idle,
running, completed, failed, cancelled, orphaned, interrupted, or
not_found.

The anchor is the server's clock on purpose: the history tools window
over the host's emerge log, which Portage stamps on the host clock, so
a window computed on the client's clock is subject to skew and misses
or repeats events. An `observed_at` value passes into `since`/`until`
verbatim — the window parser honors an explicit offset and reads a
naive value as host-local, so either rendering lands losslessly. The
poll-loop recipe (window on the previous observation's `observed_at`,
bootstrap the first call from `started_at`) lives in the status tools'
descriptions and the capability docs, not in the payload.

## Sync guard

While a repository synchronization is in flight the package tree is
being modified, so a tool that reads it would report an inconsistent
view. The tree-reading tools — package inspection, search, dependencies,
USE-flag listing, and tree-resolving set membership — refuse such a call
with a `sync_in_progress` status and a reason rather than read the tree.
Reading the tree to validate a call's input counts as reading it: a tool
that decides against tree data refuses likewise, even when its mutation
target is configuration — a license write validated against the
repositories' license inventory, a profile switch validated against the
tree's declarations. A tool that reads only configuration or the network —
the environment
report, the repository listing, the available catalog, `list_sets`, and
`sync_status` — stays callable. The refusal is one convention, checked
through a single predicate, not restated per tool; see
[Repositories](repositories.md#the-sync-guard).

## Session gate

Every host writer runs inside a session. The domain is every tool that
writes to the host: the persistent configuration and lifecycle mutators —
the filesystem mutators, the configuration writers, the profile switch, the
repository writers, the toolchain activation, the config-update resolver,
and the install and removal runs — the scratch writers (the source
extraction, the config-update drafts), the news read-state marks, and run
cancellation. A writer refuses a call with a `no_active_session` status and
a reason when no session is active, before anything mutates, and a
successful write records its call in the active session's journal. The
refusal and the recording duty are one convention, defined here once, not
restated per tool.

The exceptions are exhaustive, and they write nothing: the reads — listing,
reading, searching — and the pretend starts, which merge nothing. The
session tools themselves (`start_session`, `close_session`, the journal
readers, and `add_session_comment`) are the journal's own interface: they
are never recorded in `tools_called.json`.

When a tool checks more than one guard, the checks run in one order: the
session gate first, then the sync guard, then the tool's own gates — and
the start tool's slot claim last, so no refusal leaves the slot taken.

One session is active at a time: a `start_session` call while a session
runs refuses `session_already_active`, naming the running one. The journal,
the session lifecycle, and the seven session tools are documented in
[Session history](session-history.md); the boundary decision — the domain
by principle, the exhaustive exceptions, and the claims this supersedes —
is recorded in
[ADR 0032](adr/0032-the-session-gate-boundary.md).
