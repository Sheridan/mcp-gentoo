# Package sets

The six `*_set*` tools answer the question the read tools assume away:
**what package sets exist on this host, and what is in them?** They list the
sets, show what a set holds, create and delete *user* sets, and add or remove
atoms from a user set. This is the project's first **write** capability: the
four mutation tools change host configuration — files under
`/etc/portage/sets` — through the typed adapter and the write boundary
recorded in [ADR 0009](adr/0009-sets-write-boundary.md). `list_sets` and
`get_set` are read only. The formal requirements live in the `package-sets`
capability spec; the shared request/response conventions live in
[Query conventions](query-conventions.md).

System sets are **read-only**: the server refuses to delete, add to, or
remove from one — but it will list them and show their members. Only user
sets, the files you and `emerge --select` curate under `/etc/portage/sets`,
are editable.

## Calling them

| Tool | Arguments | What it does |
|---|---|---|
| `list_sets` | — | Every set on the host, each with its `system`/`user` kind. |
| `get_set` | `name`, `offset`, `limit` | One set's members, sorted and paginated. |
| `create_set` | `name` | Create an empty user set. |
| `delete_set` | `name` | Delete a user set. |
| `add_to_set` | `name`, `atoms` | Add a list of atoms to a user set. |
| `remove_from_set` | `name`, `atoms` | Remove a list of atoms from a user set. |

`name` is a set name; `atoms` is a list of package atoms, each conforming to
the [atom grammar](query-conventions.md#package-atom-parameters).

## System sets vs user sets

`list_sets` classifies every set the host's Portage configuration knows:

- **`user`** — the set comes from Portage's `usersets` mechanism: one
  file per set under `/etc/portage/sets`, named after the file. These are the
  sets `emerge --select` writes and these tools curate.
- **`system`** — everything else: the sets the global configuration defines
  (`world`, `system`, `security`, `selected`, `installed`, the `*-rebuild`
  family) **and** any repository-provided set (an overlay's own `sets.conf`
  section, e.g. `openresty` or `psiplus`). A repository set is file-backed
  too, but it is the repository's, not the host user's, so it is `system` and
  read-only here.

The classification is Portage's own `creator` signal — the `sets.conf` section
name that built the set — not a path guess, so a repository set and a global
set are both `system` and a `usersets` file is `user`.

```json
{
  "sets": [
    {"name": "world", "kind": "system"},
    {"name": "my-desktop", "kind": "user"}
  ]
}
```

Entries are sorted by name. A host with no user sets simply lists none.

## get_set — membership

`get_set(name)` shows what a set holds. It works for system sets and user
sets alike — read-only forbids *modification*, not *listing*.

Membership is the set's **resolved** members: Portage expands references to
other sets itself. This matters for a set defined by references — `world` is
`@profile @selected @system`, and its literal body is empty, yet the resolved
membership is every package those references pull in. `get_set` reports the
resolved members, so `world` is never shown as empty:

```json
{
  "status": "found",
  "set": "world",
  "kind": "system",
  "atoms": [">=sys-apps/baselayout-2", "acct-user/svn"],
  "total": 633,
  "offset": 0,
  "limit": 512,
  "reason": null
}
```

`atoms` is one page of the **sorted** member atoms, `total` counts them all,
and `offset`/`limit` page through the lot (default limit 512,
[query conventions](query-conventions.md#pagination)). Member atoms come back
as strings — they may carry operators or slots exactly as the set holds them
(`>=net-misc/ipcalc-ng-1.0`). A name resolving to no set reports
`set_not_found` with a `reason` and a `null` `kind`.

Resolving some system sets loads their data (`preserved-rebuild` walks the
filesystem, `security` reads GLSAs), so those calls can take a moment;
membership is re-read on every call, with no caching.

## create_set — names and collisions

`create_set` writes a new empty file under `/etc/portage/sets`. A name is
refused (`invalid_set_name`, with a `reason` naming the rule) when it is:

- empty;
- contains a path separator (`/`) — a set name is one path component;
- begins with `@` — that syntax references another set;
- begins with `.` — the `usersets` loader skips dotfiles;
- ends with `~` — the loader skips backup files;
- ends with `.metadata` — that suffix is reserved for set metadata.

A dotted name such as `my.set` is fine. A name that **collides** with an
existing set — system or user — is refused (`set_exists`): creating a user
set named `world` would silently shadow the system `world`, so the tool
refuses rather than letting Portage's registry (which only logs a
redefinition) absorb it.

## add_to_set / remove_from_set — partial application

Both take a **list** of atoms and apply it **partially**: every valid atom is
applied in one atomic write of the set file, and every atom *not* applied is
returned with a reason. One bad atom never blocks the others.

| Per-atom `reason` | Tool | When |
|---|---|---|
| `invalid_atom` | both | The string is not a valid package atom (the [grammar](query-conventions.md#package-atom-parameters) rejects it). |
| `already_in_set` | `add_to_set` | The set already carried the atom. |
| `not_in_set` | `remove_from_set` | The set does not carry the atom. |

```json
{
  "status": "ok",
  "reason": null,
  "applied": ["app-editors/mg", "net-misc/ipcalc-ng"],
  "rejected": [{"atom": "not an atom", "reason": "invalid_atom"}]
}
```

`applied` is empty and the file is left untouched when nothing applied — an
entirely invalid list changes nothing. The file keeps its comments, blank
lines, `@`-references, and any non-atom lines verbatim; the tools edit only
the atom lines they own.

## Response shape

`list_sets`:

```json
{"sets": [{"name": "world", "kind": "system"}]}
```

`get_set` (a page of sorted members; `kind` is `null` when not found):

```json
{
  "status": "found",
  "set": "world",
  "kind": "system",
  "atoms": [">=sys-apps/baselayout-2"],
  "total": 633,
  "offset": 0,
  "limit": 512,
  "reason": null
}
```

`create_set` / `delete_set` (no per-atom lists — they act on the set as a
whole):

```json
{"status": "ok", "reason": null}
```

`add_to_set` / `remove_from_set`:

```json
{
  "status": "ok",
  "reason": null,
  "applied": ["app-editors/mg"],
  "rejected": [{"atom": "nope", "reason": "invalid_atom"}]
}
```

Every response carries `status` and `reason` (`null` when the call succeeds);
`get_set` carries the membership fields above, and the edit tools carry
`applied` and `rejected`.

## Statuses

| `status` | Tool | When |
|---|---|---|
| `found` | `get_set` | The set was resolved; `atoms` is one sorted page of its members. |
| `ok` | create/delete/add/remove | The call did what it asked — for an edit, the valid atoms applied and the rest are listed under `rejected`. |
| `no_active_session` | create/delete/add/remove | No session is active — call `start_session` first. |
| `sync_in_progress` | `get_set` | A repository synchronization runs — membership resolves against the tree, which the sync is mutating. |
| `system_set` | delete/add/remove | The named set is a system set; system sets are read-only, so the write is refused. |
| `set_not_found` | get/delete/add/remove | No set carries the name. |
| `set_exists` | `create_set` | The name collides with an existing set or a file at the target path. |
| `invalid_set_name` | `create_set` | The name breaks the grammar above. |
| `invalid_page` | `get_set` | The pagination arguments (`offset`, `limit`) are outside the query-conventions domain; the membership is not read. |

The write tools are gated by the session journal like every other host
mutation: they refuse with `no_active_session` outside a session and record
their payload on success. The reads split by what they touch: `get_set`
resolves membership against the tree and carries the sync guard; `list_sets`
reads configuration only and stays callable.

A failure inside Portage itself propagates and fails the call rather than
guessing.

## An example session

```jsonc
// what is here?
{ "sets": [ {"name": "world", "kind": "system"}, {"name": "sysadmin", "kind": "user"} ] }

// what's in world? — resolved: its literal body is just @references
{ "status": "found", "set": "world", "kind": "system",
  "atoms": [">=sys-apps/baselayout-2", "acct-user/svn"],
  "total": 633, "offset": 0, "limit": 512, "reason": null }   // get_set "world"

// start a set
{ "status": "ok", "reason": null }                       // create_set "my-builds"

// curate it — one good atom, one typo
{ "status": "ok", "reason": null,
  "applied": ["app-editors/mg"],
  "rejected": [{"atom": "dev-libs/*", "reason": "invalid_atom"}] }

// the typo is reported, not swallowed; the good atom stuck
{ "status": "ok", "reason": null, "applied": [],
  "rejected": [{"atom": "dev-libs/*", "reason": "invalid_atom"}] }   // add_to_set again

// system sets refuse edits
{ "status": "system_set", "reason": "the set 'world' is a system set; system sets are read-only" }

// tear it down
{ "status": "ok", "reason": null }                       // delete_set "my-builds"
```

## The write boundary

These tools are the first to change host state. Writes go through the typed
adapter as **direct atomic file edits** — tempfile + `os.replace` in the
usersets directory — never the `emerge` subprocess, which cannot create or
delete a set at all. The full rationale, the rejected alternatives, and what
the boundary commits to are in
[ADR 0009](adr/0009-sets-write-boundary.md); the Portage API facts behind
the registry read are traps 13–16 in [Portage API
traps](portage-api-traps.md).

### Configuration: `MCP_GENTOO_PORTAGE_CONFIG_ROOT`

The set tools read the Portage config root from `MCP_GENTOO_PORTAGE_CONFIG_ROOT`
when it is set, and from `/` otherwise — the daemon's default, so production
behaviour is unchanged. The variable is a **test seam**: the integration
suite points it at a temporary directory so mutation tests exercise the real
registry and the real file-edit path without touching the host's
`/etc/portage/sets`. The keyword-configuration and repository adapters honor
it too, and the keyword fields of [package inspection](package-inspection.md)
derive their settings snapshot from it (see
[package keywords](package-keywords.md)); the remaining read tools
([search](package-search.md), [USE flags](use-flags.md)) always use `/`. Do
not set it in production.