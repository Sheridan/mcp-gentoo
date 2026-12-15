# Package masking

The three `*mask*` tools answer a question the read tools only report half
of: **which packages does Portage refuse to build on this host, and how do
we change that?** They edit the two configuration families Portage reads for
per-package masking — `/etc/portage/package.mask` (refuse) and
`/etc/portage/package.unmask` (override) — and they list what is configured.
This is the project's third **write** capability (after [package
sets](package-sets.md) and [package keywords](package-keywords.md)): the
two mutation tools change host configuration through direct atomic file
edits — the write boundary of [ADR
0009](adr/0009-sets-write-boundary.md), applied to a new configuration
family. `list_configured_masks` is read only. The formal requirements live
in the `package-masking` capability spec; the shared request/response
conventions live in [Query conventions](query-conventions.md).

Host-wide masking — the repository profiles' `package.mask` — is the
administrator's territory and stays that way. But a package the profile
masks is exactly what `unmask_package` is for: its `package.unmask` entry
overrides matching masks at any level, so a profile-masked package becomes
installable without touching the profile. The per-version picture — whether
a version is masked and why — lives in [package
inspection](package-inspection.md) (`masked`, `masking_reasons`).

## Calling them

| Tool | Arguments | What it does |
|---|---|---|
| `mask_package` | `packages`, `reason` | Mask the listed packages — record why, remove what would cancel it. |
| `unmask_package` | `packages` | Unmask the listed packages — remove mask records, record the override. |
| `list_configured_masks` | `atom` (optional) | Every configured record of both families, or the filter's subset. |

`packages` is a list of package atoms; `reason` is one free-text sentence
shared by the whole batch. `atom` filters the listing.

## What masking means in Portage

`MaskManager` stacks masks repo profiles → user profiles → the user's
`package.mask`, and then applies one override rule that shapes everything
these tools do: **any matching `package.unmask` entry cancels a matching
mask** — a profile mask, and the user's own `package.mask` alike.

The loader reads these files **line by line as bare atoms**: `grabfile`
strips every field from the first `#` on, and the whole comment-stripped
line goes to Portage's atom parser — so free text after an atom makes the
record invalid and Portage ignores it (trap 35 in [Portage API
traps](portage-api-traps.md)). A reason can only live in a trailing
comment: `mask_package` writes `atom # reason`, the repository's own
`profiles/package.mask` carries reasons in comment blocks, and a
hand-written trailing-text line is invisible to the tools and left
untouched for the operator. Only the user's `package.mask` may carry
negative `-atom` removals (Portage's user-level mask cancellation) — these
tools never write one and refuse it as input.

## The symmetric pair

The two write tools are inverses, and each guarantees its own end state:

- `mask_package(packages, reason)` writes the canonical mask record **and
  removes the packages' exact unmask records** — an unmask entry would
  cancel the mask, and a tool whose write silently does nothing is the
  worst outcome for an LLM-readable contract. The removed records are
  named in the result with file and line.
- `unmask_package(packages)` removes the packages' mask records **and
  records the canonical unmask entry**. The entry is recorded
  unconditionally: it is the override that makes a profile-masked package
  installable, and the tool never evaluates the live masking state to
  decide whether it is "needed". For a package nothing masks, the entry is
  inert and idempotent — honest noise, not a wrong answer.

After a successful call, a package `mask_package` applied is masked by
exactly one record with no exact unmask entry; a package `unmask_package`
applied carries an unmask entry with no mask record. No contradictory
configuration survives either tool.

The `reason` is required for `mask_package` — a mask record documents why
the package is masked, and an empty one is refused — and is written into
every record of the call as a trailing comment, whitespace-normalised to a
single line: the one loader-valid place it can live. An atom that already
carries a mask record is reported `already_masked` with its existing
reason preserved: the tools never change a recorded reason. Replacing one
is the round trip — `unmask_package` then `mask_package` — which converges,
because each step's cleanup undoes what the previous step recorded.

Neither write tool has a `not_found` outcome: each always records its own
entry for a valid, un-gated package.

## The one-record-per-package invariant

Both write tools maintain **one configuration record per package**, in the
canonical file `/etc/portage/package.<mask|unmask>/<category>` — created
when absent. Records of the targeted package scattered elsewhere (another
file of the directory, a duplicate line in the canonical file) are
consolidated into it automatically — the first in scan order survives,
verbatim with its comment — and the result says where the others came from:

```json
{
  "status": "ok",
  "reason": null,
  "applied": [
    {
      "atom": "dev-libs/openssl",
      "added": true,
      "already_masked": false,
      "existing_reason": "",
      "removed_unmask": [
        {"file": "/etc/portage/package.unmask/dev-libs", "line_number": 3,
         "atom": "dev-libs/openssl", "reason": ""}
      ],
      "consolidated_from": [
        {"file": "/etc/portage/package.mask/misc",
         "line_number": 7, "atom": "dev-libs/openssl", "tokens": ["old reason"]}
      ]
    }
  ],
  "rejected": []
}
```

Consolidation matches **exact atom strings**: `cat/pkg` and `=cat/pkg-9999`
are different records and are never merged. Comments, blank lines, and every
other line pass through byte-for-byte; the tools edit only the lines they
own. `unmask_package` shapes the same detail with `already_present`,
`removed_mask`, and `overridden_wildcards`.

## Wildcard policy

Wildcard records (`dev-ruby/* some reason`, `*/*`) are a first-class form
of the configuration *file* — Portage reads them — but the tools refuse to
create them and never remove them. They gate, they do not get rewritten:

| Status | Scope | When |
|---|---|---|
| `category_wildcard_unsupported` | per package | `cat/*` or `*/*` was passed in `packages`. Whole-category setup is not supported — call once per package. |
| `negative_atom_unsupported` | per package | `-category/package` was passed. The tools never write Portage's user-level mask removals — the reason names `unmask_package` (withdraw a user record) and `mask_package` (mask instead). |
| `covered_by_wildcard` | per package | An existing wildcard record would make the operation a no-op or leave it ineffective (the mapping below). The reason names the file; consult the operator before replacing the wildcard with per-package records. |
| `migration_blocked_by_wildcards` | call | The single file being migrated carries wildcard lines. Nothing is migrated; the reason names every offending line. |

The `covered_by_wildcard` mapping follows the override rule:

| Tool | Wildcard record that gates | Why |
|---|---|---|
| `mask_package` | wildcard **mask** | the package is already masked — a per-package record adds nothing |
| `mask_package` | wildcard **unmask** | it would cancel the new mask, and wildcards are never removed |
| `unmask_package` | wildcard **unmask** | the package is already unmasked — an exact entry adds nothing |
| `unmask_package` | *(wildcard mask does **not** gate)* | the entry legitimately overrides the wildcard for that one package; the result names the wildcards it overrides |

## Migration: single file to directory

Portage accepts both families as a file or a directory; the canonical form
for these tools is the directory. The first **write** operation against a
single-file configuration migrates that family: every line moves to the
file named after its category, comments attach to the record of the atom
line that follows, orphaned trailing comments and unparseable lines move to
`_unclassified_`, and blank lines drop. The conversion is crash-safe — the
original is kept as a hidden temporary backup until the split content is
verified, then removed; a failed conversion restores it, and a crashed one
is completed by the next write. Reads never migrate, and the two families
migrate **independently**: an `unmask_package` call leaves a file-form
`package.mask` untouched. The cross-family cleanup removes records from the
opposite family in whichever form it carries — line surgery needs no
migration.

## Partial application and statuses

The write tools apply a batch **partially**: each package is judged on its
own and every package not applied comes back with a reason — a full English
instruction that names the next call.

| Per-package `reason` | Tool | When |
|---|---|---|
| `invalid_atom` | both | The string is not an atom the configuration grammar accepts — a bare CPV without `=`, a bare category, `*`. |
| `category_wildcard_unsupported` | both | `cat/*` or `*/*` was passed as a package. |
| `negative_atom_unsupported` | both | `-category/package` was passed as a package. |
| `covered_by_wildcard` | both | A covering wildcard record gates per the mapping above. |

| Call-level `status` | Tool | When |
|---|---|---|
| `ok` | mask/unmask/list | The call did what it asked; per-package detail is in `applied`/`rejected` (writes) or `masks`/`unmasks` (list). |
| `no_active_session` | mask/unmask | No session is active — call `start_session` first. |
| `empty_parameter` | mask/unmask | `packages` was empty — or `mask_package`'s `reason` was empty; the reason names it. |
| `migration_blocked_by_wildcards` | mask/unmask | The migration gate fired; nothing was touched. |
| `invalid_atom` | list | The filter is not a configuration-entry atom form. |

The write tools are gated by the session journal like every other host
mutation: they refuse with `no_active_session` outside a session and record
their payload on success. The listing tool is state-neutral and ungated.

## `list_configured_masks` — the overview

The read-only answer to "what is configured in masking?": both families,
both forms, one entry per configuration line. Each mask entry carries the
atom as written and its reason — the trailing comment's text, empty for a
bare record; each unmask entry carries the atom. Wildcard records the
configuration already carries are listed like any other; lines the loader
does not read — free text after the atom, or an atom the grammar refuses —
are not records and are left out.

The optional `atom` filter accepts the configuration-entry forms: omitted or
`*/*` lists everything, `cat/*` one category in both families, an exact
atom its records. An absent or empty configuration is a successful empty
result, never an error. Nothing is migrated or modified by a read.

```json
{
  "status": "ok",
  "reason": null,
  "masks": [{"atom": "dev-libs/openssl", "reason": "broken with glibc 2.41"}],
  "unmasks": [{"atom": "gui-wm/hyprland"}]
}
```

## What these tools never do

- Never touch `make.conf`, the profiles, or `ACCEPT_KEYWORDS` — global
  masking and acceptance stay the administrator's job.
- Never write a wildcard record or a negative atom; never remove or
  restructure a wildcard record or a configuration file they did not
  create.
- Never write free text after an atom — the loader ignores such a line;
  the reason rides as a comment.
- Never evaluate the live masking state — no tool asserts that a package
  *is* masked beyond what the files show; `inspect_package` reports the
  resolved picture.
- Never change a recorded reason — `already_masked` preserves it, and
  replacing it is the documented round trip.

## An example session

```jsonc
// what is configured in masking on this host?
{ "status": "ok", "reason": null,
  "masks": [], "unmasks": [ {"atom": "gui-wm/hyprland"} ] }   // list_configured_masks

// mask a package that an unmask record would cancel — the cleanup names it
{ "status": "ok", "reason": null,
  "applied": [ {"atom": "gui-wm/hyprland", "added": true, "already_masked": false,
                "existing_reason": "",
                "removed_unmask": [ {"file": "/etc/portage/package.unmask/gui-wm",
                                     "line_number": 2, "atom": "gui-wm/hyprland",
                                     "reason": ""} ],
                "consolidated_from": []} ],
  "rejected": [] }                                              // mask_package

// make a profile-masked package installable — the override entry lands
{ "status": "ok", "reason": null,
  "applied": [ {"atom": "gui-wm/hyprland", "added": true, "already_present": false,
                "removed_mask": [], "overridden_wildcards": [], "consolidated_from": []} ],
  "rejected": [] }                                              // unmask_package

// the mask is already there — the reason is preserved, nothing changes
{ "status": "ok", "reason": null,
  "applied": [ {"atom": "gui-wm/hyprland", "added": false, "already_masked": true,
                "existing_reason": "broken with glibc 2.41",
                "removed_unmask": [], "consolidated_from": []} ],
  "rejected": [] }                                              // mask_package

// a category wildcard says no, and points at the operator
{ "status": "ok", "reason": null, "applied": [],
  "rejected": [ {"atom": "dev-ruby/*", "reason": "category_wildcard_unsupported",
                 "detail": "Setting masking for a whole category ... Call the tool once per package instead.",
                 "covering": []} ] }                            // mask_package

// Portage's negative atom is refused with the supported ways named
{ "status": "ok", "reason": null,
  "applied": [ ... ],
  "rejected": [ {"atom": "-dev-libs/openssl", "reason": "negative_atom_unsupported",
                 "detail": "Negative atoms (...) are not supported ... call unmask_package ... call mask_package.",
                 "covering": []} ] }                            // unmask_package
```

## The write boundary

Writes are **direct atomic file edits** — tempfile + `os.replace` in the
target directory — never the `emerge` subprocess, which has no command that
edits mask configuration at all, and never a Portage write API, of which
`MaskManager` has none. The boundary rationale is
[ADR 0009](adr/0009-sets-write-boundary.md) applied to this configuration
family. The masking semantics behind the override rule and the loader
grammar are verified against Portage 3.0.83 and recorded in [Portage API
traps](portage-api-traps.md); the family-agnostic file machinery — scanner,
plan, migration — is shared with the keyword tools in `mcp_gentoo.config_files`.

### Configuration: `MCP_GENTOO_PORTAGE_CONFIG_ROOT`

The masking tools read the Portage config root from
`MCP_GENTOO_PORTAGE_CONFIG_ROOT` when it is set, and from `/` otherwise —
the daemon's default, so production behaviour is unchanged. Like the set,
repository, and keyword adapters, the variable is a **test seam**: the
integration suite points it at a temporary directory so mutation tests
exercise the real migration and file-edit path without touching the host's
`/etc/portage`. Do not set it in production.