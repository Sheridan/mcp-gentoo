# Package inspection

The `inspect_package` tool reports what the package tree and the installed
database know about a Gentoo package: the versions available, the
repositories carrying each version, the architectures and USE flags each
version carries, the keyword tokens the host's configuration records for a
version and the keyword it is accepted with on this host, which of those
flags are currently enabled, whether the version is installed or masked,
where an installed version came from and what its installation record holds,
and which sets the package belongs to.
It is **read only** — it never installs, removes, merges, unmerges, or
syncs, and no package database lock is held after a call returns. The
formal requirements live in the `package-inspection` capability spec; the
read boundary is [ADR 0003](adr/0003-typed-portage-facade.md) and
[ADR 0007](adr/0007-read-write-split-applied.md). The keyword fields are
reported here and curated with the [package keywords](package-keywords.md)
tools.

## Calling it

| Argument | Required | Meaning |
|---|---|---|
| `package` | yes | A package atom, `category/package` (no version). |
| `version` | no | A version. When named, only that version is reported; a version the tree does not carry is reported as not found, never substituted. When omitted, every version available in the tree is reported. |

## Response shape

The tool answers with a JSON object:

```json
{
  "status": "found | package_not_found | version_not_found | invalid_atom",
  "package": "net-misc/ipcalc-ng",
  "version": "1.0.3",
  "sets": ["world"],
  "versions": [ ... ],
  "reason": null
}
```

`status` is what tells the outcomes apart: `versions` is empty exactly when
the status reports a not-found outcome, so "unknown package" is never
mistaken for "a package with no versions". `package` and `version` echo the
request (`version` is `null` when none was named). `sets` is present and
empty for a not-found result — membership is resolved only for a package
the tree carries. `reason` carries the human- and LLM-readable explanation
for every non-found status — `null` when the result is found; for
`invalid_atom` (a form Portage rejects, query-conventions) it names the
accepted forms.

## Version fields

Each entry of `versions` carries the reported fields:

| Field | Meaning |
|---|---|
| `cpv` | The full `category/package-version` identifier. |
| `description` | The version's `DESCRIPTION` as recorded in the tree; empty when none is recorded. Per version: a package can change its description between versions. |
| `architectures` | The `KEYWORDS` exactly as the tree records them — unstable (`~amd64`) and masked (`-x86`) included, never filtered. |
| `configured_keywords` | The keyword tokens the host's configuration records for this version — the `package.accept_keywords` and legacy `package.keywords` entries that match it, with Portage's own matching (version pins, operators, slots, wildcards) and the "~arch" default of a tokenless record materialised; empty when nothing is configured. Curated with the [package keywords](package-keywords.md) tools. |
| `effective_keywords` | The tokens by which this version is accepted on the server host — its tree `KEYWORDS` resolved against the host's `ACCEPT_KEYWORDS` and the configured tokens; empty when no accepted token covers it. A fact about keyword acceptance, never a masking verdict — `masked` and `masking_reasons` remain the masking fields. |
| `envs` | The env files that apply to this version on the server host — the env names of every `package.env` record matching it, in cumulative application order (least-to-most specific, the `*/*` global record first), matched as Portage itself matches configuration atoms to versions; empty when no env applies, and the version is still reported. These report *which* env files apply — an env's `USE` setting is **not** folded into the USE-flag fields below, which stay the host baseline. Curated with the [package env](package-env.md) tools. |
| `available_use_flags` | The version's `IUSE` flags, without the default-enabled `+` marker. |
| `enabled_use_flags` | The supported flags whose bare name appears in the effective USE setting. |
| `disabled_use_flags` | The remaining supported flags. A `-flag` token in USE matches nothing here, so the flag stays disabled — which is what it means. |
| `installed` | Whether the version is present in the installed database. |
| `masked` | Whether the masking lookup returned any reason for this version. |
| `masking_reasons` | The reasons this version is masked on the host, phrased for LLM clients — `package.mask` for a mask-configuration or profile mask, keyword requirements in the dependency tools' vocabulary, other mechanisms (LICENSE, PROPERTIES, RESTRICT, EAPI) passed through as reported. Empty exactly when `masked` is false; the `package.mask` label does not attribute a user or profile source. The configuration behind the reasons is managed by the [package masking](package-masking.md) tools. |
| `repositories` | Every configured repository carrying this version, sorted by name. The order carries no priority semantics. |
| `license` | The version's `LICENSE` exactly as the tree records it; empty when none is recorded. |
| `homepage` | The version's `HOMEPAGE` verbatim; empty when the tree records none. |
| `slot` | The version's `SLOT` verbatim (`0`, `0/4`). |
| `live` | Whether the tree records the version as a live ebuild (`live` among `PROPERTIES`). |
| `restricted` | The version's `RESTRICT` tokens (`mirror`, `strip`, …); empty when none are recorded. |
| `required_use` | The `REQUIRED_USE` constraints exactly as recorded, unparsed. |
| `src_uri` | The `SRC_URI` exactly as recorded — verbatim, however long. |
| `installed_from` | The repository the installation came from, as the installed database records it (`null` when the version is not installed or the record names none). |
| `installed_use` | The USE flags recorded at build time — host-derived ones (`abi_*`, `elibc_*`) included, as the record carries them (`null` when not installed). |
| `installed_at` | The build time as host-local ISO-8601 with offset, rendered from the vdb epoch (`null` when not installed). |
| `repo_revision` | The repository → git-commit map recorded at build time (`null` when the record carries none — 289 of the target host's 2172 installed packages do not). |
| `inherited` | The eclasses recorded as inherited at build time (`null` when not installed). |

Versions are ordered by Gentoo version semantics, oldest first. The five
installation fields are `null` for a version that is not installed; every
other field is present for every version, empty where the tree records
nothing.

## Which copy the metadata describes

When several configured repositories carry the same version, `description`,
`architectures`, the USE flags, `masked`, and `masking_reasons` describe the
copy from the **highest-priority repository** — while `repositories` still
names every carrier. The resolution is declared behavior, never a silent
fact: it is trap 10 in [Portage API traps](portage-api-traps.md), and the
spec states it as a requirement.

## Sets

`sets` reports the package's membership: the sorted names of every resolved
set the package belongs to. Membership is judged at package level — an atom
in a set that names the package counts, whether or not it pins a version or
slot (the `Atom.cp` comparison the set search scope established).

Only a whitelisted, Portage-implemented set is ever resolved: user sets,
repository file-based sets, `world`, `system`, every `-rebuild` set except
`module-rebuild`, and `security`. Behind the whitelist stands a provenance
guard — a set whose class comes from code outside the Portage package is
never resolved, whatever its name. Both exist to keep the call read-only
and bounded: third-party set code mutates the tree when resolved as root,
`module-rebuild` costs 22.6 s, and the graph-built sets add seconds per
call (traps 20–21 in [Portage API traps](portage-api-traps.md)). A package
belonging to none of the resolved sets reports an empty list; the empty
list is a definitive outcome, never an absence.

## What "enabled" and "masked" reflect

Both reflect **the server host's own keyword and USE configuration** — the
same `make.conf` the server process reads. The same package can therefore
report differently on two hosts, and that is accepted: the flag answers
"is this masked *on the machine this server runs on*", which is what a
caller of this API wants. The enabled/disabled USE split is the effective
USE setting, not the IUSE default markers.

`configured_keywords` and `effective_keywords` carry the same host
relativity: they answer what *this* host's keyword configuration grants and
accepts — `architectures` remains the tree's own declaration, untouched.
`effective_keywords` being empty is a fact about acceptance, never a
masking verdict; `masked` and `masking_reasons` remain the masking fields.

`envs` carries the same host relativity: it answers which
[package env](package-env.md) files *this* host's configuration applies to the
version, in the cumulative order Portage sources them. It reports the applying
env files, **not** their effect — an env that sets `USE` is listed here, but
its flags are not folded into `enabled_use_flags` / `disabled_use_flags`, which
stay the host baseline; no per-package USE resolution is introduced. The env
file's content is readable with the file tools.

`masking_reasons` is the same lookup's phrasing as `masked` — the boolean
says *that* a version is masked, the list says *why*, and the mechanism
names the remedy: a `package.mask` reason is what
[package masking](package-masking.md)'s `unmask_package` overrides, a
keyword requirement is what its `add_keywords` accepts. The list is empty
exactly when `masked` is false, and the `package.mask` label does not
attribute the mask to a user record or a profile.

## What a call costs

Set membership resolution dominates: ~4 s measured on the target host, the
`security` set's GLSA cycle (~2.6 s over 3872 advisory files) alone. The
call is serialized on the Portage lock while it runs — the operating
strategy of [ADR 0008](adr/0008-scan-per-call-with-warmup.md). The startup
warm-up plain-reads the tree's GLSA files, so the first call does not pay
the cold-cache penalty (~10 s measured).

## Failure behaviour

A failure inside Portage itself — for example, a masking lookup that
raises, or a whitelisted set whose load fails — propagates and fails the
call. Every version in a successful result states a definitive `masked`
value; guessing a flag instead of reporting one would not. The Portage API
traps behind these entry points are documented in [Portage API
traps](portage-api-traps.md).

## Read-only, verified

The read-only guarantee is not a comment — an integration test snapshots the
whole installed database before and after calls for every curated package
and asserts that the vdb write-path lock target is free afterwards. See
`tests/integration/test_package_inspection.py`.