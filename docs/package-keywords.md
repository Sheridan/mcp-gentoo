# Package keywords

The three `*_keywords*` tools answer a question the read tools only report
half of: **which keywords does Portage accept for these packages on this
host, and how do we change that?** They accept and withdraw keyword tokens —
the stability configuration of individual packages — in
`/etc/portage/package.accept_keywords`, and they list what is configured.
This is the project's second **write** capability (after [package
sets](package-sets.md)): the two mutation tools change host configuration
through direct atomic file edits — the write boundary of
[ADR 0009](adr/0009-sets-write-boundary.md), applied to a new configuration
family. `list_configured_keywords` is read only. The formal requirements live
in the `package-keywords` capability spec; the shared request/response
conventions live in [Query conventions](query-conventions.md).

The host-wide acceptance (`ACCEPT_KEYWORDS` in `make.conf` and the profiles)
is the administrator's territory and stays that way — these tools never touch
it. They manage the per-package overrides in `package.accept_keywords`, the
file Portage reads for "accept *this* keyword for *that* package". The
resolved per-version picture of a package — what it declares in the tree,
what the configuration grants, and what it is accepted with on this host —
lives in [package inspection](package-inspection.md) (`architectures`,
`configured_keywords`, `effective_keywords`).

## Calling them

| Tool | Arguments | What it does |
|---|---|---|
| `add_keywords` | `packages`, `keywords` | Accept keyword tokens for the listed packages. |
| `remove_keywords` | `packages`, `keywords` | Withdraw exactly those tokens from the listed packages. |
| `list_configured_keywords` | `atom` (optional) | Every configured record, or the filter's subset. |

`packages` is a list of package atoms; `keywords` is a list of keyword
tokens. `atom` filters the listing.

## Keyword tokens

A token is `**` — the accept-anything wildcard, the form live ebuilds
(`KEYWORDS=""`) need — or an architecture name with an optional `~` prefix:

| Token | Meaning |
|---|---|
| `amd64` | the stable keyword of that architecture |
| `~amd64` | the testing (unstable) keyword |
| `**` | accept anything — how a `9999` live ebuild is installed |

One invalid token refuses the **whole call** with `invalid_keyword`: the
token list is shared by every package of the call, and a partial keyword
application would be ambiguous. The grammar is open — Portage has no closed
list of architectures — so `~x64-macos` is as valid as `~amd64`; what the
grammar refuses cannot be an acceptance token at all (`-x86` is a mask, a
bare `~` or `**~` is not a token).

## The one-record-per-package invariant

Both write tools maintain **one configuration record per package**, in the
canonical file `/etc/portage/package.accept_keywords/<category>` — created
when absent. Records of the targeted package scattered elsewhere (another
file of the directory, the legacy `package.keywords`, a duplicate line in the
canonical file) are consolidated into it automatically, and the result says
where they came from:

```json
{
  "status": "ok",
  "reason": null,
  "applied": [
    {
      "atom": "dev-libs/openssl",
      "added": ["~x86"],
      "already_present": [],
      "removed": [],
      "consolidated_from": [
        {"file": "/etc/portage/package.accept_keywords/misc",
         "line_number": 3, "atom": "dev-libs/openssl", "tokens": ["~amd64"]}
      ]
    }
  ],
  "rejected": []
}
```

Consolidation matches **exact atom strings**: `cat/pkg` and `=cat/pkg-9999`
are different records and are never merged. Merged token order is stable —
existing tokens keep theirs, requested tokens append, duplicates collapse.
Comments, blank lines, and every other line pass through byte-for-byte; the
tools edit only the lines they own.

## Wildcard policy

Wildcard records (`dev-ruby/* ~amd64`, `*/* ~amd64`) are a first-class form
of the configuration *file* — Portage reads them — but the tools refuse to
create them and gate on existing ones:

| Status | Scope | When |
|---|---|---|
| `category_wildcard_unsupported` | per package | `cat/*` or `*/*` was passed in `packages`. Whole-category setup is not supported — call once per package. |
| `covered_by_wildcard` | per package | An existing wildcard record covering the package grants at least one requested token (add **and** remove). The reason names the file; consult the operator before replacing the wildcard with per-package records — otherwise a remove would leave the wildcard granting the token. |
| `migration_blocked_by_wildcards` | call | The single file being migrated carries wildcard lines. Nothing is migrated; the reason names every offending line. |

A wildcard record that grants **none** of the requested tokens never gates —
it is simply not this call's business.

## Migration: single file to directory

Portage accepts `package.accept_keywords` as a file or a directory; the
canonical form for these tools is the directory. The first **write**
operation against a single-file configuration migrates it: every line moves
to the file named after its category, comments attach to the record of the
atom line that follows, orphaned trailing comments and unparseable lines move
to `_unclassified_`, and blank lines drop. The conversion is crash-safe — the
original is kept as a hidden temporary backup until the split content is
verified, then removed; a failed conversion restores it, and a crashed one
is completed by the next write. Reads never migrate. Wildcard lines block
the migration untouched (above).

## The legacy `package.keywords`

Portage still reads the old `package.keywords` file (and warns about its own
deprecation for internal callers). The tools drain it **per targeted atom**:
its records consolidate into the canonical file like any other source, and
the legacy file itself is never deleted or restructured — an emptied remnant
is left for the administrator. Untouched atoms in the legacy file are none
of the tools' business.

## Partial application and statuses

The write tools apply a batch **partially**: each package is judged on its
own and every package not applied comes back with a reason.

| Per-package `reason` | Tool | When |
|---|---|---|
| `invalid_atom` | both | The string is not an atom the configuration grammar accepts — a bare CPV without `=`, a bare category, `*`. |
| `category_wildcard_unsupported` | both | `cat/*` or `*/*` was passed as a package. |
| `covered_by_wildcard` | both | A covering wildcard record grants a requested token (above). |
| `not_found` | `remove_keywords` | The atom has no record, or its records carry none of the requested tokens. |

| Call-level `status` | Tool | When |
|---|---|---|
| `ok` | add/remove/list | The call did what it asked; per-package detail is in `applied`/`rejected` (writes) or `entries` (list). |
| `no_active_session` | add/remove | No session is active — call `start_session` first. |
| `empty_parameter` | add/remove | `packages` or `keywords` was empty — the reason names it. |
| `invalid_keyword` | add/remove | A token broke the grammar — the reason names it and the valid forms. |
| `migration_blocked_by_wildcards` | add/remove | The migration gate fired; nothing was touched. |
| `invalid_atom` | list | The filter is not a configuration-entry atom form. |

The write tools are gated by the session journal like every other host
mutation: they refuse with `no_active_session` outside a session and record
their payload on success. The listing tool is state-neutral and ungated.

`remove_keywords` preserves the remainder of a line: removing `~amd64` from
`cat/pkg ~amd64 ~x86` leaves `cat/pkg ~x86`. A record left without tokens is
removed, returning the package to the keywords its tree defines — which for
a testing-only ebuild on a stable host means *masked*, not *stable*: the
tools restore the tree's truth, they do not manufacture acceptance.

## `list_configured_keywords` — the overview

The read-only answer to "what is configured in keywords?": one entry per
configuration line — the atom as written plus its tokens — so `cat/pkg
~amd64` and `=cat/pkg-9999 **` stay distinguishable. Wildcard records the
configuration already carries are listed like any other; lines whose atom the
grammar refuses are not records (Portage never reads them) and are left out.
The scope is `package.accept_keywords` only, in both forms; the legacy
`package.keywords` is not part of the listing.

The optional `atom` filter accepts the configuration-entry forms: omitted or
`*/*` lists everything, `cat/*` one category, an exact atom its records. An
absent or empty configuration is a successful empty result, never an error.

```json
{
  "status": "ok",
  "reason": null,
  "entries": [
    {"atom": "dev-libs/openssl", "tokens": ["~amd64", "~x86"]},
    {"atom": "=sys-apps/portage-9999", "tokens": ["**"]}
  ]
}
```

## What these tools never do

- Never touch `make.conf`, the profiles, or `ACCEPT_KEYWORDS` — global
  acceptance stays the administrator's job.
- Never touch `package.unmask` — a different mechanism, out of scope.
- Never interpret or extend masking — `masked` stays
  [package inspection](package-inspection.md)'s field; an empty
  `effective_keywords` there is a fact ("no accepted token covers this
  version"), never a masking verdict.
- Never write a tokenless record or a wildcard record; never delete or
  restructure a configuration file they did not create.

## An example session

```jsonc
// what is configured for this package's world?
{ "status": "ok", "reason": null,
  "entries": [ {"atom": "dev-libs/openssl", "tokens": ["~amd64"]} ] }  // list_configured_keywords

// accept testing for a package — the record lands in the category file
{ "status": "ok", "reason": null,
  "applied": [ {"atom": "dev-ruby/rails", "added": ["~amd64"],
                "already_present": [], "removed": [], "consolidated_from": []} ],
  "rejected": [] }                                                    // add_keywords

// a live ebuild from master: pin the version, accept anything
{ "status": "ok", "reason": null,
  "applied": [ {"atom": "=sys-apps/portage-9999", "added": ["**"], ...} ],
  "rejected": [] }                                                    // add_keywords

// the category wildcard says no, and points at the operator
{ "status": "ok", "reason": null, "applied": [],
  "rejected": [ {"atom": "dev-ruby/*", "reason": "category_wildcard_unsupported",
                 "detail": "Setting keywords for a whole category ... Call the tool once per package instead.",
                 "covering": []} ] }                                  // add_keywords

// withdraw one token; the remainder stays
{ "status": "ok", "reason": null,
  "applied": [ {"atom": "dev-libs/openssl", "added": [], "already_present": [],
                "removed": ["~amd64"], "consolidated_from": []} ],
  "rejected": [] }                                                    // remove_keywords
```

## The write boundary

Writes are **direct atomic file edits** — tempfile + `os.replace` in the
target directory — never the `emerge` subprocess, which has no command that
edits keyword configuration at all. The boundary rationale is
[ADR 0009](adr/0009-sets-write-boundary.md) applied to this configuration
family; the Portage API facts behind the grammar and the acceptance model
are traps 29–34 in [Portage API traps](portage-api-traps.md).

### Configuration: `MCP_GENTOO_PORTAGE_CONFIG_ROOT`

The keyword tools read the Portage config root from
`MCP_GENTOO_PORTAGE_CONFIG_ROOT` when it is set, and from `/` otherwise —
the daemon's default, so production behaviour is unchanged. Like the set and
repository adapters, the variable is a **test seam**: the integration suite
points it at a temporary directory so mutation tests exercise the real
migration and file-edit path without touching the host's `/etc/portage`. Do
not set it in production.