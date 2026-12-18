# Config file updates

The four `*config*` tools answer the question the installation tools raise
but never answer themselves: **a merge left config conflicts — what now?**
When an update overwrites an admin-modified CONFIG_PROTECT file, Portage
keeps the live file and lands the package's new default beside it as a
`._cfgNNNN_<name>` file, prints an `IMPORTANT … needs updating` notice, and
exits 0 — outside a TTY it never prompts (trap 51). The host tools that
resolve those conflicts (`etc-update`, `dispatch-conf`) are interactive
menus with no clean non-interactive contract; these tools are the server's
own resolution loop, under the write boundary recorded in
[ADR 0027](adr/0027-config-update-write-boundary.md).

One rule governs everything here, and every conflict-facing response
carries it: **the correct values are the ones from before the update — the
live file carries them — while the format is always the new one.** The
pending `._cfg` file is the package's new default, never a statement about
what your config should say. When the diff shows a format-level change,
read the owning package's documentation and the host news before merging:
renames and migrations are documented there. The formal requirements live
in the `config-file-updates` capability spec; the shared request/response
conventions live in [Query
conventions](query-conventions.md).

## Calling them

| Tool | Arguments | What it does |
|---|---|---|
| `list_config_files_updates` | `offset`, `limit` | Every conflicted live path with its pending versions, owner, and state. |
| `get_config_update_diff` | `path`, `pending` | The unified diff of one conflict plus its change statistics. |
| `get_config_update_draft` | `path`, `pending` | A marker-merge draft of one conflict under the scratch root. |
| `update_package_configuration` | `path`, `action`, `draft_path`, `notes` | Resolves one conflict: keep, accept, or merge. |

`path` is always the **live** config file's absolute path — the row's `path`
from the listing. `pending` optionally names an exact pending `._cfg` file
when a conflict carries several versions; omitted, the latest wins (the one
`accept_new` installs). The two read tools need no session; the draft and
the resolver are host mutations — the draft writes under the scratch root,
the journal is its cleanup breadcrumb — and run inside a session.

## What counts as pending

The scan mirrors Portage's own end-of-run state scan
(`portage.util.find_updated_config_files`, trap 58) in pure Python: files
matching `._cfg????_*` under each `CONFIG_PROTECT` entry minus
`CONFIG_PROTECT_MASK`, with portage's `.*~` and `.*.bak` exclusions, hidden
directories pruned, and each pending file mapped to its live path — the
same directory, the basename minus the `._cfgNNNN_` prefix. Subdirectory
files are attributed to their own paths (the emerge notice attributes them
to the parent directory and arrives in two shapes, which is exactly why the
notice is never parsed). Protect entries that exist but cannot be read are
surfaced as problems with a reason, never dropped; entries that do not
exist are skipped, the way portage's scan skips them.

The scan is state-based, so it sees conflicts from any origin — including
ones older than the daemon — and the completed-run snapshot rides the same
scan (below).

## list_config_files_updates — the inventory

Read only, paginated per the query conventions — arguments outside the
pagination domain refuse with `invalid_page` before the scan runs. One row per conflicted
live path: `pending` (every `._cfg` file for it, number-ordered), `owner`
(the installed package from the vdb, `null` when the database names none —
reported, never dropped), and `live_matches_record`.

That last flag deserves its trap-59 caveat: after a conflict merge the vdb
`CONTENTS` entry records the **new default's** md5, not the kept live
file's. So `false` means the conflict is unresolved — the live file still
differs from what the package would install — and `true` means the live
file matches the package's record. It is a state hint, not a verdict on who
edited what; the diff is the primary signal.

The result carries the resolution rule (`guidance`) once, at the top level.

## get_config_update_diff — the scale of the change

The unified diff of the live file against the selected pending version, plus
the line statistics that tell how big the change is: `added` (lines the
update brings), `removed` (lines it drops), `changed` (lines it rewrites —
the pending side of a replace region), and the `similarity` ratio. A diff
past the full-read limit is truncated with an explicit announcement, never
silently, and points at `read_file`'s range mode for the full texts.
Unreadable or oversized inputs refuse with the file tools' own classified
statuses.

The guidance is unconditional: the statistics inform the caller's judgment
of scale, the server does not decide what is "format-level". Small diff,
surgical `edit_file`; large or format-level rewrite — documentation first.

## get_config_update_draft — the marker scaffold

For the merges too big for blind `edit_file`, the tool generates a
two-way marker merge under the scratch root (`/tmp/mcp-gentoo`, the
source-extraction precedent): identical regions of the live file and the
pending update pass through byte-identical, and every diverging region
becomes a `<<<<<<< current` / `=======` / `>>>>>>> update` block naming
both sides. Edit the draft with `edit_file`, then apply it with
`update_package_configuration`.

Two-way is not a simplification — it is the honest maximum: the three-way
base (the old package default) is generally unrecoverable, the vdb keeping
only md5s and the old version's documentation being removed with the old
merge. Drafts are owner-only (`0600`, because a config can carry secrets),
deterministic per conflict — re-calling regenerates and **replaces any
in-progress edits** — and every response carries the cleanup hint: the
scratch root is temporary and cleared on reboot. A protected scratch root
refuses the whole call, the way source extraction does. No session is
required: a draft changes no host state.

## update_package_configuration — the resolution

The session-gated resolver; its successes are recorded in the session
journal, its refusals never are. It acts only on paths that actually hold a
pending file — with no conflict there is nothing to resolve, and the tool
is not a general config writer. The actions map the `etc-update` menu:

| Action | Pending files | Live file |
|---|---|---|
| `keep_existing` | deleted | untouched, byte-identical — the pre-update values simply win |
| `accept_new` | deleted | the latest pending version, installed atomically with the live file's owner and mode preserved |
| `merge` + `draft_path` | deleted | the resolved draft, validated first, installed atomically the same way |
| `merge` (no draft) | deleted | untouched — the acknowledgment of a manual `edit_file` merge |

The draft validation is the gate: it must exist, lie under the scratch
root, and carry no unresolved conflict markers (`unresolved_markers`; a
stray bare `=======` line in legitimate content is not a marker — only
openers and orphan closers count). A manual merge is the caller's statement,
not the server's finding — the server cannot verify it, and the journal
plus the optional `notes` carry the audit.

The protections around it: `no_active_session` without a session;
`no_pending_update` for a path without conflicts; `unsupported_file_type`
for a live path that exists but is not a regular file (symlinked configs
are an honest refusal — etc-update's REPLACE-style handling is a possible
future change, not a silent one today); and `protected_path` — with the
shared status, the machine-readable rule, and the pattern named — whenever
the built-in floor or an operator `[protected_paths]` pattern covers the
target. Where protection refuses a path, protection wins: the draft still
generates for inspection, but applying it is the operator's own hands,
outside the server.

confmem (`/var/lib/portage/config`) is never written: Portage records the
produced update at merge time itself, so a later identical merge is
suppressed by Portage, and `accept_new` makes the live file equal the new
default anyway.

## The completed-run snapshot

A completed real install or update run's `install_status` carries a
`config_updates` block, taken once at completion through the same state
scan and shaped like the news block: `updates_pending` with one
`by_path` row per conflicted live path and its pending count,
`no_updates_pending` when the host is quiet, or `unavailable` with a reason
when the scan could not be taken — and a scan failure never fails the run.
The pending reason carries the values-vs-format rule and points at the
tools. Pretend and uninstall runs merge nothing, and failed or cancelled
runs carry no snapshot: `list_config_files_updates` is the discovery path
for conflicts from any origin.

## The write boundary

`src/mcp_gentoo/config_updates.py` is the only shipped module that writes
conflict resolutions, and the suite enforces it: the boundary audit in
`tests/unit/test_portage_boundary.py` fails when any other module
references the `._cfg` pattern in code. The permitted-tool list is exactly
the four tools above; a future tool that needs the conflict family joins
the list through its own change and an amendment to
[ADR 0027](adr/0027-config-update-write-boundary.md), which also records
the rejected alternatives — shelling out to `etc-update`, a full-content
merge parameter, GNU `diff3`, a protection override, and confmem writes.