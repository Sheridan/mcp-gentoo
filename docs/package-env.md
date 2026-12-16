# Package environment

The `package-env` tools manage the host's **per-package environment
overrides** — the finest-grained build tuning Portage offers.
`/etc/portage/package.env` maps package atoms to env files, and
`/etc/portage/env/<name>` holds each env file: a make.conf fragment
(`CFLAGS`, `USE`, `FEATURES`, …) applied when the matching package builds.
Four tools cover the family: two read-only (`list_configured_envs`,
`inspect_env`) and two mutators (`add_package_env`, `remove_package_env`) that
edit the mapping through direct atomic file edits — the write boundary of
[ADR 0028](adr/0028-package-env-write-boundary.md). The formal requirements live
in the `package-env` capability spec; the shared request/response conventions
live in [Query conventions](query-conventions.md); the loader facts are recorded
in [Portage API traps](portage-api-traps.md) (trap 62).

The per-version picture — which env files apply to a version — also lives in
[package inspection](package-inspection.md) (`inspect_package`'s `envs` field).
The env file *content* is a make.conf fragment the
[filesystem tools](filesystem-tools.md) read and write; this family owns the
atom→env mapping and the existence of the referenced files, not their content.

## Calling them

| Tool | Arguments | What it does |
|---|---|---|
| `list_configured_envs` | `atom` (optional) | Both sides of the configuration: the env files and the `package.env` records. |
| `inspect_env` | `env` | One env: its file and every atom it applies to. |
| `add_package_env` | `packages`, `envs` | Assign env file(s) to package atoms, creating a missing env file empty. |
| `remove_package_env` | `packages`, `envs` (optional) | Detach env from package atoms, deleting an env file the removal orphans. |

`atom` filters the listing's records; `env` names one env file. `packages` is a
list of package atoms; `envs` is a list of env names (relative to
`/etc/portage/env`, e.g. `lto.conf`), one list shared by the whole call.

## What per-package env means in Portage

Portage reads `/etc/portage/package.env` through the same `grabdict_package`
loader as the keyword and mask families, so the file semantics are shared — and
so is one fact that shapes everything here (trap 62): **a same-atom record is
merged across every file that names it.** An atom listed in three files yields
one record whose env-name list is the concatenation, in file order. A `*/*`
record is folded into the global configuration at load and applies to every
package; it never appears as a per-package record.

An env name is a path relative to `/etc/portage/env` and carries its extension
(`lto.conf`, `no-march-native.conf`). A record naming a file that is not there
is only a **silent warning** at build time — Portage never fails on a dangling
reference — so a tool that wrote one would create a mapping that quietly does
nothing. These tools surface that drift instead: `list_configured_envs` flags a
record whose env file is missing as **dangling**, an env file no record
references as **orphan**, and `add_package_env` creates a missing env file empty
rather than writing a reference to nothing.

Env files apply in list order — the last one to set a scalar variable wins — so
the order of an atom's env names is meaningful. `add_package_env` appends new
names after the existing ones and never reorders what the operator wrote.

## `list_configured_envs` — the overview

Reports both sides of the configuration in one call:

- **env files** under `/etc/portage/env` — each with its path, whether it
  exists, the atoms referencing it, and an `orphan` flag;
- **records** in `package.env` — each with the atom as written, its env names,
  and its file-and-line provenance, plus a `dangling` flag when a named env file
  is absent.

The `atom` filter takes the configuration-entry forms: omitted or `*/*` lists
every record, `cat/*` one category's records, an exact atom that atom's records.
Wildcard records the configuration already carries are listed like any other —
the read side reports what is there; refusing wildcards as *input* is a
write-side policy. The env-file side is always reported in full, because orphan
and dangling status are facts about the whole configuration. Only lines the
loader reads are records; an absent or empty configuration is a successful empty
result.

## `inspect_env` — the reverse lookup

The mirror of [package inspection](package-inspection.md): `inspect_package`
answers "which envs apply to this package?", `inspect_env` answers "which atoms
does this env apply to?". Given one env name it reports the env file's path and
whether it exists, plus every config atom whose record names it — each with
file-and-line provenance and its **full env list**, the application-order
context. Atoms are reported as written; a `cat/*` or `*/*` record is not
expanded into the tree. An env with no file and no referencing record is a
successful `not_found`, never an error; an env a record references whose file is
absent is reported `ok` with the file marked missing (dangling).

## `add_package_env` — assigning env

Maps each package atom to the named env files in its category's
`package.env` record. New env names append to an atom's existing list; an env
name already present is reported `already_present` and not added twice. An env
file that does not exist is **created empty** (parents included) and the result
reports it was created and still needs configuring — the mapping is never a
silent reference to nothing. Records of the same atom scattered across other
files consolidate into the canonical category record, reported under
`consolidated_from`; a single-file configuration is migrated to the directory
form first, and a wildcard line in that file blocks the migration untouched.

The call applies partially: each package is judged on its own, and every package
the call does not apply comes back with a reason. The env-name list is shared by
the call, so an unsafe name refuses the whole call.

## `remove_package_env` — withdrawing env

Detaches the named env files from each package atom's record; with `envs`
omitted it detaches the atom from **every** env. An atom whose env list empties
has its record removed entirely — never left as an empty line. An env file the
removal leaves referenced by **no** record — counting every record including
hand-written `category/*` and `*/*` — is **deleted**, but only when *this call*
orphaned it: a file already orphaned before the call is left for the operator
(`list_configured_envs` flags it). Deletion is confined to a regular file under
`/etc/portage/env`, resolves no symlink escape, and every deleted path is
reported. This is the family's one destructive operation, scoped deliberately
(ADR 0028).

Removal is idempotent: detaching an env the records do not carry is a no-op,
reported applied with nothing removed — there is no `not_found` refusal. Records
consolidate and a single-file configuration migrates as in `add_package_env`.

## Validation and refusals

Both write tools share the input policy:

- **Atoms** — `category/package`, `=category/package-version`, and operator
  forms, judged against the `package.env` loader grammar. A category wildcard
  (`cat/*`) or the global wildcard (`*/*`) is refused
  `category_wildcard_unsupported` (call the tool once per package); a
  USE-bracket atom (`cat/pkg[foo]`) is refused `invalid_atom` — per-package env
  carries no USE support, and the bracket would be a misleading promise. One
  invalid atom never blocks the others.
- **Env names** — a safe name is relative to `/etc/portage/env`, with
  subdirectories allowed. A name with whitespace, an absolute path, or a `..`
  component is unsafe; because `envs` is one list shared by the call, a single
  unsafe name refuses the whole call `invalid_env_name` and writes nothing.
- **Empty parameters** — an empty `packages` list, or an empty `envs` list for
  `add_package_env` (or an explicitly empty one for `remove_package_env`, whose
  omission means "every env"), is refused `empty_parameter`. No file changes.

## What these tools never do

- The read tools never modify anything; a read never migrates, consolidates, or
  rewrites.
- Never touch `make.conf`, the profiles, or the other configuration families —
  the env configuration is `/etc/portage/package.env` and `/etc/portage/env`.
- Never edit an env file's content — that is a make.conf fragment the file
  tools own; the family creates a missing file empty and never fills it.
- Never write a wildcard record or a USE-bracket atom, and never delete an env
  file a removal did not orphan or one outside `/etc/portage/env`.
- Never expand a wildcard record into the tree — atoms are reported as written.

## An example session

```jsonc
// what is configured in per-package env on this host?
{ "status": "ok", "reason": null,
  "env_files": [ {"name": "lto.conf", "path": "/etc/portage/env/lto.conf",
                  "referenced_by": ["dev-util/rr", "dev-python/numpy"], "orphan": false} ],
  "records": [ {"atom": "dev-python/numpy", "envs": ["lto.conf", "no-march-native.conf"],
                "file": "/etc/portage/package.env/numpy", "line_number": 1, "dangling": false} ] }
                                                     // list_configured_envs

// assign an env to a package — a missing env file is created empty and flagged
{ "status": "ok", "reason": null,
  "applied": [ {"atom": "dev-python/numpy", "added": true, "already_present": false,
                "consolidated_from": []} ],
  "rejected": [], "created_env_files": ["no-march-native.conf"], "deleted_env_files": [] }
                                                     // add_package_env

// withdraw it — the record narrows and the orphaned env file is deleted
{ "status": "ok", "reason": null,
  "applied": [ {"atom": "dev-python/numpy", "removed_envs": ["no-march-native.conf"],
                "record_removed": false, "consolidated_from": []} ],
  "rejected": [], "created_env_files": [],
  "deleted_env_files": ["/etc/portage/env/no-march-native.conf"] }
                                                     // remove_package_env

// a category wildcard is refused, and changes nothing
{ "status": "ok", "reason": null, "applied": [],
  "rejected": [ {"atom": "dev-libs/*", "reason": "category_wildcard_unsupported",
                 "detail": "Setting env for a whole category ... Call the tool once per package instead."} ] }
                                                     // add_package_env

// an env nothing references and no file backs — a fact, not an error
{ "status": "not_found", "reason": "no env file 'nosuch.conf' under /etc/portage/env and no package.env record references it",
  "env_name": "nosuch.conf", "file_path": "/etc/portage/env/nosuch.conf",
  "file_exists": false, "referencing": [] }          // inspect_env
```

## The write boundary

Writes are **direct atomic file edits** — tempfile + `os.replace` in the target
directory — never the `emerge` subprocess and never a Portage write API.
`portage_env.py` is the only module that writes `/etc/portage/package.env` or
`/etc/portage/env`; the boundary rationale and the scoped-deletion rule are
[ADR 0028](adr/0028-package-env-write-boundary.md), and the boundary audit in
`tests/unit/test_portage_boundary.py` fails when any other module references
those paths. The family-agnostic file machinery — scanner, plan, migration — is
shared with the keyword and mask tools in `mcp_gentoo.config_files`.

### Configuration: `MCP_GENTOO_PORTAGE_CONFIG_ROOT`

The env tools read the Portage config root from `MCP_GENTOO_PORTAGE_CONFIG_ROOT`
when it is set, and from `/` otherwise — the daemon's default, so production
behaviour is unchanged. Like the keyword, mask, and set adapters, the variable
is a **test seam**: the integration suite points it at a temporary directory so
the mutation and migration paths are exercised against a real configuration tree
without touching the host's.