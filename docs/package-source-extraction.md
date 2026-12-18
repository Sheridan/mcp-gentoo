# Source extraction

The `extract_package_source` tool answers the question the documentation
tools raise but never answer themselves: **what does the code say?** The
source tree behind a package's distfiles carries docstrings, in-tree
READMEs, tests, and build logic that no man page does. The tool lists the
package's SRC_URI distfiles, downloads the missing ones by asking
Portage, and unpacks every archive under a scratch root so the LLM client
can browse the tree with the ordinary filesystem tools
(`list_directory`, `read_file`, `search_files`). The formal requirements
live in the `package-source-extraction` capability spec; the shared
request/response conventions live in [Query
conventions](query-conventions.md).

It is the one tool of the documentation-discovery set that **writes to
disk** — and the only place it writes is the scratch root
(`/tmp/mcp-gentoo` by default) plus DISTDIR, through Portage. The tree,
the installed database, and the system configuration are never touched.
Every archive lands under a per-package directory named after the
flattened CPV (`<category>-<package>-<version>`), within a subdirectory
named after the distfile.

## Calling it

| Argument | Meaning |
|---|---|
| `package` | A package atom in the query-conventions grammar. Works for tree-only packages — nothing needs to be installed. |
| `version` | A version. When omitted, **every** version in the tree is processed, oldest first, each under its own directory (query-conventions: omitted filters yield the full set). |

The call refuses with `sync_in_progress` while a synchronization runs —
it reads tree metadata like every tree reader.

## What comes back

Every response carries the same keys for every status — `status`,
`reason`, `package`, `version`, `scratch_root`, `distdir`, `versions`,
`total_extracted_bytes`, `total_files`, `cleanup_hint`:

```json
{
  "status": "ok",
  "reason": null,
  "package": "app-misc/hello",
  "version": null,
  "scratch_root": "/tmp/mcp-gentoo",
  "distdir": "/storage/ceph/gentoo/distfiles",
  "versions": [
    {
      "cpv": "app-misc/hello-2.12.1",
      "distfiles": [
        {
          "filename": "hello-2.12.1.tar.gz",
          "uri": "mirror://gnu/hello/hello-2.12.1.tar.gz",
          "mirror_repository": null,
          "condition": null,
          "status": "extracted",
          "reason": null,
          "path": "/tmp/mcp-gentoo/app-misc-hello-2.12.1/hello-2.12.1",
          "size_bytes": 819200,
          "file_count": 42
        }
      ]
    }
  ],
  "total_extracted_bytes": 819200,
  "total_files": 42,
  "cleanup_hint": "Extracted source tree(s) under /tmp/mcp-gentoo: … When you are done with them, ask the user for permission and then delete each directory with delete_path(recursive=true)."
}
```

The overall `status` reflects the mix: `ok` when no entry failed,
`partial` when some succeeded and some failed, `failed` when nothing
could be resolved. Call-level refusals are `no_active_session`,
`invalid_atom`, `package_not_found`, `version_not_found`,
`protected_path`, and `sync_in_progress`.

### Every distfile is accounted for

The result vocabulary, per entry — nothing is silently dropped:

| Status | Meaning |
|---|---|
| `extracted` | The archive was present (or downloaded) and unpacked; `path`, `size_bytes`, and `file_count` name what landed. |
| `already_extracted` | The target directory already held an extraction — the path is reported, nothing is refreshed or overwritten. |
| `skipped` | A USE-conditional SRC_URI entry (`doc? ( … )`): reported with its condition text, never fetched. |
| `download_failed` | Portage could not produce the distfile; the reason carries the tail of its output, including lock contention — reported, never retried. |
| `extract_failed` | The archive was refused or broke: a member was absolute, traversing, or link-escaping, or the tool failed — the reason names the member, and what was written stays on disk flagged. |
| `limits_exceeded` | A budget stopped the unpacking; the reason carries the counts reached. |
| `missing_dependency` | A format needs an external tool that is not installed — the reason names the package (e.g. `app-arch/zstd`). |
| `unsupported_format` | The bytes match no known format; the reason names what was detected. |

### Safety

Unpacking is safe by construction. Tar goes through the stdlib safe
filter (`filter='data'`) **plus** an explicit member validation that
refuses absolute paths and parent traversal outright — the stdlib filter
strips a leading slash instead of refusing, and the spec asks for
refusal. Zip has no stdlib filter, so the same validation guards it, and
zip entries are written as regular files even when they denote links.
Formats are detected by magic bytes, never by file name: tar.gz, tar.bz2,
tar.xz, plain tar, and zip through the stdlib; zstd through the external
`zstd`/`tar` tools with the byte budget enforced by the pump itself.
Filenames coming from SRC_URI renames (`=>`) are validated before any
path join — a crafted rename can never steer a write outside the scratch
root. The protection model is consulted for the scratch root before
anything is created: a protected root refuses the call with
`protected_path`.

### The cleanup obligation

The tool keeps no registry of what it extracted and never deletes
anything itself. Every extracted entry carries its `path`, `size_bytes`,
and `file_count`, and a successful call carries a `cleanup_hint`: the
scratch root is under `/tmp` and is also cleared on reboot; when the work
is done, **ask the user for permission**, then delete each directory with
`delete_path(recursive=true)`. The hint is part of the contract, not a
courtesy — an LLM client that forgets it leaves scratch behind until the
reboot clears it.

### Downloads

A distfile missing from DISTDIR is fetched by `emerge --fetchonly
=<category>/<package>-<version>` — the documented CLI, so mirror
selection, Manifest verification, and resume come from Portage itself
rather than a new download path. One attempt per version, bounded by
`download_timeout_seconds`; a failure carries Portage's error tail and
is never retried automatically. USE-conditional entries are never
downloaded — they are reported as `skipped` with their condition.

## Configuration

The `[extraction]` section bounds the tool; defaults apply when the
section is absent (`deployment/config.example.toml` documents each):

| Key | Default | Bounds |
|---|---|---|
| `root` | `/tmp/mcp-gentoo` | The scratch root; must be absolute. On a tmpfs host where extraction RAM matters, point it at disk. |
| `max_total_bytes` | 536870912 (512 MiB) | The per-call extracted-bytes cap, enforced member by member. |
| `max_files` | 20000 | The per-call extracted-file-count cap. |
| `download_timeout_seconds` | 300 | The timeout of the `emerge --fetchonly` download. |