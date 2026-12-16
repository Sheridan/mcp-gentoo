# Package licenses

The nine `*license*` tools answer a question the read tools only report half
of: **which licenses does this host accept, and how do we change that?** They
edit the license-acceptance configuration Portage reads —
`/etc/portage/package.license` — and they list what the host knows. The key
is the **license**, not the package: accepting a license applies to every
package it matches, and the default target is the global atom `*/*`. This is
the project's write capability for the license family: the four mutation tools
change host configuration through direct atomic file edits — the write
boundary of [ADR 0009](adr/0009-sets-write-boundary.md), applied to a new
configuration family. The five read tools are read only. The formal
requirements live in the `package-license` capability spec; the shared
request/response conventions live in [Query
conventions](query-conventions.md).

Host-wide `ACCEPT_LICENSE` in `make.conf` is the administrator's territory and
stays that way. But a package whose license is not accepted is exactly what
these tools are for: a `*/* <license>` record in `package.license` is folded
into the global `ACCEPT_LICENSE` by Portage itself, so a license accepted here
is accepted host-wide without touching `make.conf`. The per-version license —
what a version's `LICENSE` field says — lives in [package
inspection](package-inspection.md).

## Calling them

| Tool | Arguments | What it does |
|---|---|---|
| `accept_license` | `license`, `atom` (default `*/*`) | Accept a license — record it, remove any decline. |
| `decline_license` | `license`, `atom` (default `*/*`) | Decline a license — record it, remove any acceptance. |
| `accept_license_group` | `group`, `atom` (default `*/*`) | Accept a license group (`@GROUP`). |
| `decline_license_group` | `group`, `atom` (default `*/*`) | Decline a license group (`-@GROUP`). |
| `list_licenses` | — | Every license the repositories carry, with its status. |
| `list_license_groups` | — | Every license group the repositories define. |
| `list_configured_licenses` | `atom` (optional) | Every configured record of `package.license`. |
| `show_license` | `license` | The text of one license. |
| `show_license_group` | `group` | A group's members and its expanded licenses. |

`license` / `group` is one name; `atom` defaults to the global `*/*` — the
recommended form. The five read tools take no mutation and need no session.

## What license acceptance means in Portage

`LicenseManager` stacks the host's accept configuration — `ACCEPT_LICENSE` in
`make.conf` and the profiles, plus the user's `package.license` — and checks
every package's `LICENSE` against it before installing. Two rules shape
everything these tools do:

- **`*/*` records fold into the global accept list.** `config.py` calls
  `extract_global_changes`, which pops the `*/*` entries out of
  `package.license` and appends their tokens to `ACCEPT_LICENSE`. A
  `*/* <license>` record is therefore exactly "accept `<license>` host-wide"
  (trap 45 in [Portage API traps](portage-api-traps.md)).
- **The accept algebra is ordered.** `*` accepts every license, `-*` clears
  the accepted set, `-X` discards one, a bare `X` is accepted when the package
  carries it — processed in order, so `* -MIT` and `-MIT *` resolve the way
  Portage resolves them.

The loader reads `package.license` with the same grammar as the keyword
family: `cat/pkg`, `=cat/pkg-1.0`, operator forms, the `cat/*` and `*/*`
wildcards, and `::repo` suffixes are all valid entry atoms (trap 44). Unlike
the keyword and masking families, the license family **accepts the wildcards
as targets** — `*/*` is the global lever, never a refusal.

## The definite two-state model

Portage carries three license states: a license can be accepted, declined, or
simply never mentioned. The tools expose **two** — accepted and declined — and
read "never mentioned" as declined, but they **never write an undefined
record**. Every write leaves a definite state:

- `accept_license(X)` writes the bare token `X` and removes any `-X` for the
  same atom — the license ends **accepted**.
- `decline_license(X)` writes the negated token `-X` and removes any `X` for
  the same atom — the license ends **declined**.

The pair ends in exactly one definite state, never both and never neither. The
round trip converges: accept → decline → accept leaves exactly the accepted
record. Accepting an already-accepted license is reported `already_present`
and changes nothing; declining an already-declined license likewise. A license
the configuration never mentioned reads declined already — declining it
records the decision explicitly.

The same rule carries the `*` / `-*` tokens (`accept_license("*")` accepts
every license, `decline_license("*")` declines every one) and the license
groups.

## License groups

A license group is a named set of licenses defined in the repositories'
`profiles/license_groups` files (and the optional `/etc/portage/license_groups`).
`list_license_groups` reports the merge — a group defined in several
repositories unions its members (Portage's own merge, trap 46).
`show_license_group` reports a group's raw member tokens **and** its fully
expanded concrete-license list, with nested `@GROUP` references resolved the
way Portage resolves them.

A group is recorded as a unit: `accept_license_group(FREE)` writes
`*/* @FREE` — the `@`-prefixed token, **unexpanded** — and Portage expands it
at read time. `decline_license_group(FREE)` writes `*/* -@FREE`. The group
name is validated against the group inventory; an unknown group is refused
`group_not_found`.

## Validation against the repositories

Before a write or a show, the name is validated against what the host
actually carries:

| Tool | Validated against | Refusal |
|---|---|---|
| `accept_license` / `decline_license` / `show_license` | the merge of the repositories' `licenses/` directories | `license_not_found` |
| `accept_license_group` / `decline_license_group` / `show_license_group` | the merge of the repositories' `license_groups` | `group_not_found` |

A refused call modifies nothing. The reason names the next call
(`list_licenses` / `list_license_groups`) so the client can discover what the
host knows.

## Migration: single file to directory — and the wildcard seam

Portage accepts `package.license` as a file or a directory; the canonical form
for these tools is the directory. The first **write** operation against a
single-file configuration migrates it: every line moves to the file named
after its category. The conversion is crash-safe — the original is kept as a
hidden temporary backup until the split content is verified, then removed; a
failed conversion restores it, and a crashed one is completed by the next
write. Reads never migrate.

The license family's seam: where the keyword and masking families **gate**
their migration on wildcard records, the license family treats `*/*` and
`cat/*` as first-class targets and migrates them into their category file like
any other record. The host's own `package.license` is a single file carrying
`*/* *` — it migrates to `package.license/*` carrying that record, untouched.

## The one-record-per-atom invariant

After a successful write, each targeted atom carries at most one configuration
record in the canonical file `/etc/portage/package.license/<category>`.
Records of the same atom scattered elsewhere are consolidated into it and the
result says where they came from:

```json
{
  "status": "ok",
  "reason": null,
  "license": "GPL-2",
  "atom": "*/*",
  "token": "GPL-2",
  "added": true,
  "already_present": false,
  "removed_opposite": [
    {"file": "/etc/portage/package.license/misc", "line": 3,
     "atom": "*/*", "tokens": ["-GPL-2"]}
  ],
  "consolidated_from": [
    {"file": "/etc/portage/package.license/other", "line": 1,
     "atom": "*/*", "tokens": ["MIT"]}
  ]
}
```

`removed_opposite` names the records that carried the opposite form the call
took away; `consolidated_from` names the scattered records absorbed. Both
carry file and line. Comments, blank lines, and every other line pass through
byte-for-byte; the tools edit only the lines they own. A configuration file is
never deleted, even when it empties.

## Statuses

| Call-level `status` | Tool | When |
|---|---|---|
| `ok` | all | The call did what it asked; the detail is in the payload. |
| `no_active_session` | the four write tools | No session is active — call `start_session` first. |
| `sync_in_progress` | the eight tree-reading or tree-validating tools | A repository synchronization runs — the inventory, the group definitions, and the license texts are tree data, and the writes validate the name against that inventory. |
| `invalid_atom` | writes + `list_configured_licenses` | The atom is not one the loader grammar accepts. |
| `license_not_found` | license writes + `show_license` | No repository's `licenses/` carries the name. |
| `group_not_found` | group writes + `show_license_group` | No repository's `license_groups` defines the name. |

The write tools are gated by the session journal like every other host
mutation: they refuse with `no_active_session` outside a session, then — in the
session → sync gate order — with `sync_in_progress` while a repository
synchronization runs, because the name validation reads the repositories' tree
inventory; a refused write modifies no configuration. Of the five read tools,
the four that report tree data (`list_licenses`, `list_license_groups`,
`show_license`, `show_license_group`) refuse with `sync_in_progress` likewise,
per the shared [query conventions](query-conventions.md) sync-guard rule. Only
`list_configured_licenses`, which reads `/etc/portage/package.license` and the
atom grammar, is state-neutral and stays callable mid-sync.

## The read tools

`list_licenses` is the inventory: every license the repositories carry, each
with a binary status — `accepted` when the host's effective configuration
accepts it, `declined` otherwise (a license never mentioned reads declined).
The status is Portage's own accept algebra applied over the inventory, so it
reflects `ACCEPT_LICENSE`, the `*/*` records, and the groups exactly as
Portage evaluates them.

```json
{
  "licenses": [
    {"name": "GPL-2", "status": "accepted"},
    {"name": "linux-fw-redistributable", "status": "declined"}
  ]
}
```

`list_configured_licenses` is the overview of what `package.license` carries:
each entry is the atom as written plus its license tokens — a negated token
(`-GPL-2`) is a declined record, a bare one an accepted one. The optional
`atom` filter accepts the configuration-entry forms: omitted or `*/*` lists
everything, `cat/*` one category, an exact atom its records.

`show_license` returns one license's text, read from the **base repository**
(the main repository, gentoo) when it carries it and otherwise from the first
overlay that does; the result names the repository it came from.
`show_license_group` returns a group's raw members and its expanded licenses.

```json
{
  "status": "ok",
  "reason": null,
  "group": "BINARY-REDISTRIBUTABLE",
  "members": ["@FREE", "linux-fw-redistributable", "..."],
  "licenses": ["BSD", "GPL-2", "..."]
}
```

## What these tools never do

- Never touch `make.conf`, the profiles, or `ACCEPT_LICENSE` directly — the
  global baseline stays the administrator's job; a `*/*` record is the tool's
  global lever and Portage folds it in.
- Never write an undefined record — every write is a definite accepted or
  declined state.
- Never expand a group in the file — the `@GROUP` token is written unexpanded;
  Portage expands it at read time.
- Never write a license or group no repository carries — the name is validated
  first.
- Never evaluate the live install state — no tool asserts that a package *can*
  be installed beyond what the configuration shows.
- Never delete or restructure a configuration file they did not create.

## An example session

```jsonc
// which licenses does this host accept?
{ "licenses": [ {"name": "GPL-2", "status": "accepted"},
                {"name": "linux-fw-redistributable", "status": "declined"} ] }  // list_licenses

// accept the license a firmware package needs — globally
{ "status": "ok", "reason": null, "license": "linux-fw-redistributable",
  "atom": "*/*", "token": "linux-fw-redistributable", "added": true,
  "already_present": false, "removed_opposite": [], "consolidated_from": [] }  // accept_license

// decline it again — the definite two-state round trip
{ "status": "ok", "reason": null, "license": "linux-fw-redistributable",
  "atom": "*/*", "token": "-linux-fw-redistributable", "added": true,
  "already_present": false, "removed_opposite": [ ... ], "consolidated_from": [] }  // decline_license

// accept a group as a unit
{ "status": "ok", "reason": null, "group": "BINARY-REDISTRIBUTABLE",
  "atom": "*/*", "token": "@BINARY-REDISTRIBUTABLE", "added": true,
  "already_present": false, "removed_opposite": [], "consolidated_from": [] }  // accept_license_group

// a license no repository carries says no, and points at the inventory
{ "status": "license_not_found",
  "reason": "The license 'NOPE' is not carried by any configured repository's licenses/ directory ...",
  "license": "NOPE", "atom": "*/*", "token": "NOPE",
  "added": false, "already_present": false, "removed_opposite": [], "consolidated_from": [] }

// the text of one license, base repository first
{ "status": "ok", "reason": null, "license": "GPL-2",
  "text": "GNU GENERAL PUBLIC LICENSE ...", "repository": "gentoo" }  // show_license
```

## The write boundary

Writes are **direct atomic file edits** — tempfile + `os.replace` in the
target directory — never the `emerge` subprocess, which has no command that
edits license configuration at all, and never a Portage write API, of which
`LicenseManager` has none. The boundary rationale is
[ADR 0009](adr/0009-sets-write-boundary.md) applied to this configuration
family. The license semantics behind the `*/*` fold, the accept algebra, and
the group expansion are verified against Portage 3.0.83 and recorded in
[Portage API traps](portage-api-traps.md) (traps 44–47); the family-agnostic
file machinery — scanner, plan, migration — is shared with the keyword and
masking tools in `mcp_gentoo.config_files`.

### Configuration: `MCP_GENTOO_PORTAGE_CONFIG_ROOT`

The license tools read the Portage config root from
`MCP_GENTOO_PORTAGE_CONFIG_ROOT` when it is set, and from `/` otherwise — the
daemon's default, so production behaviour is unchanged. Like the set,
repository, keyword, and masking adapters, the variable is a **test seam**: the
integration suite points it at a temporary directory so mutation tests
exercise the real migration and file-edit path without touching the host's
`/etc/portage`. Do not set it in production.