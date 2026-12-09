# Package inspection

The `inspect_package` tool reports what the package tree and the installed
database know about a Gentoo package: the versions available, the
architectures and USE flags each version carries, which of those flags are
currently enabled, and whether the version is installed or masked. It is
**read only** — it never installs, removes, merges, unmerges, or syncs, and
no package database lock is held after a call returns. The formal
requirements live in the `package-inspection` capability spec; the read
boundary is [ADR 0003](adr/0003-typed-portage-facade.md) and
[ADR 0007](adr/0007-read-write-split-applied.md).

## Calling it

| Argument | Required | Meaning |
|---|---|---|
| `package` | yes | A package atom, `category/package` (no version). |
| `version` | no | A version. When named, only that version is reported; a version the tree does not carry is reported as not found, never substituted. When omitted, every version available in the tree is reported. |

## Response shape

The tool answers with a JSON object:

```json
{
  "status": "found | package_not_found | version_not_found",
  "package": "net-misc/ipcalc-ng",
  "version": "1.0.3",
  "versions": [ ... ]
}
```

`status` is what tells the outcomes apart: `versions` is empty exactly when
the status reports a not-found outcome, so "unknown package" is never
mistaken for "a package with no versions". `package` and `version` echo the
request (`version` is `null` when none was named).

## Version fields

Each entry of `versions` carries the seven reported fields plus the
identifier:

| Field | Meaning |
|---|---|
| `cpv` | The full `category/package-version` identifier. |
| `description` | The version's `DESCRIPTION` as recorded in the tree; empty when none is recorded. Per version: a package can change its description between versions. |
| `architectures` | The `KEYWORDS` exactly as the tree records them — unstable (`~amd64`) and masked (`-x86`) included, never filtered. |
| `available_use_flags` | The version's `IUSE` flags, without the default-enabled `+` marker. |
| `enabled_use_flags` | The supported flags whose bare name appears in the effective USE setting. |
| `disabled_use_flags` | The remaining supported flags. A `-flag` token in USE matches nothing here, so the flag stays disabled — which is what it means. |
| `installed` | Whether the version is present in the installed database. |
| `masked` | Whether the masking lookup returned any reason for this version. |

Versions are ordered by Gentoo version semantics, oldest first.

## What "enabled" and "masked" reflect

Both reflect **the server host's own keyword and USE configuration** — the
same `make.conf` the server process reads. The same package can therefore
report differently on two hosts, and that is accepted: the flag answers
"is this masked *on the machine this server runs on*", which is what a
caller of this API wants. The enabled/disabled USE split is the effective
USE setting, not the IUSE default markers.

## Failure behaviour

A failure inside Portage itself — for example, a masking lookup that raises
— propagates and fails the call. Every version in a successful result states
a definitive `masked` value; guessing a flag instead of reporting one would
not. The four Portage API traps behind these entry points are documented in
[Portage API traps](portage-api-traps.md).

## Read-only, verified

The read-only guarantee is not a comment — an integration test snapshots the
whole installed database before and after calls for every curated package
and asserts that the vdb write-path lock target is free afterwards. See
`tests/integration/test_package_inspection.py`.