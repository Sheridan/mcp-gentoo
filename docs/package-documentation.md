# Package documentation

The two documentation tools complete the discovery set: the
`get_package_documentation` map says **where** a package's documentation
lives, and the `read_package_documentation` reader serves its **content**.
Together with [URL fetch](url-fetch.md) and
[Source extraction](package-source-extraction.md) they answer the
questions the package tools raise but never answer themselves: what does
this package document, and what does it say? The formal requirements live
in the `package-documentation` capability spec; the shared
request/response conventions live in [Query
conventions](query-conventions.md).

Both tools are read only in the strongest sense: the map makes no network
request and writes nothing; the reader decompresses in memory and never
touches the filesystem for anything but reading.

## The map: `get_package_documentation`

| Argument | Meaning |
|---|---|
| `package` | A package atom in the query-conventions grammar. Works for tree-only packages. |
| `version` | A version. When omitted, every version in the tree is mapped, oldest first. |
| `offset`, `limit` | Pagination — default limit **512**, the query-conventions default, applied like every other list on the server. Arguments outside the domain refuse with `invalid_page`. |

The map inventories, for every version:

- **The installed documentation** — from the package's own database
  records (vdb CONTENTS), never from filesystem guessing: man pages
  (`/usr/share/man/**`), info files (`/usr/share/info/*.info*`), the
  package's `/usr/share/doc/<family>` directory, and its other recorded
  `/usr/share` entries (`data` — licenses, help, completions). Ownership
  is a fact, not a name heuristic; directory, device, and FIFO records
  are containers and stay out.
- **The tree's pointers** — the homepage, the upstream URLs derived from
  metadata.xml remote-ids, and the metadata.xml file itself. The map
  never inlines content: `longdescription` and maintainer details ride in
  the metadata entry's `detail` as facts, and the reader serves the file.
- **The ebuild artifacts** — the installed database's copy of the ebuild,
  the repository ebuild, the repository's `files/` patch directory, and
  the repository ChangeLog. Live ebuilds additionally get their
  `*_REPO_URI` values as hints, extracted from the ebuild **text** — the
  ebuild is read, never sourced or executed.
- **The distfiles** — every SRC_URI entry with its DISTDIR status;
  USE-conditional entries are reported `skipped` with their condition.

Every entry is a typed pointer:

```json
{
  "kind": "man",
  "cpv": "app-misc/mc-4.8.33",
  "location": "/usr/share/man/man1/mc.1.bz2",
  "compressed": "bz2",
  "size_bytes": 35621,
  "status": "found",
  "read_with": "read_package_documentation",
  "detail": null
}
```

The `read_with` hint is the map's contract with its consumers: local
files name `read_package_documentation`, URLs name `fetch_url`, distfiles
name `extract_package_source`, the patch directory names
`list_directory`. An LLM understands the flow from the response alone.

### Entry statuses

`found` (the file exists / the pointer is derived), `missing` (recorded
but gone, or no repository carries the version), `skipped` (a
USE-conditional distfile — reported with its condition, never fetched),
and `not_installed` — the local categories of a tree-only package are
reported `not_installed`, never omitted, because the installed database
is the only source of local file records.

Refusals: `invalid_atom`, `package_not_found`, `version_not_found`, and
`sync_in_progress` (the map reads tree metadata, like every tree reader).
Sources are ordered by kind (man, info, doc, data, ebuild-copy, ebuild,
patches, changelog, metadata, upstream, repo-uri, distfile), then CPV,
then location — deterministic for an unchanged system.

## The reader: `read_package_documentation`

| Argument | Meaning |
|---|---|
| `path` | Any absolute path — the map's sources are pointers, not a whitelist. Relative paths are refused. |
| `mode`, `lines`, `start_line` | The `read_file` contract: `full` (default), `head`, `tail`, `range` with 1-based `start_line`. |

The reader is `read_file` with the documentation layer added:

- **Transparent decompression** — gz, bz2, xz through the stdlib; zstd
  through the external `zstd` tool (without it, `missing_dependency`
  naming `app-arch/zstd`). The caps of `[read_limits]` apply
  post-decompression: a bomb hits `file_too_large`, not memory.
- **Format naming** — the response says what you are holding:
  `man-roff`, `info`, `html`, or `text`, detected from content (a `.TH`
  macro, an `Info:`/`File:` header, a doctype), with the file name as the
  tie-breaker the spec allows. Man roff and info are served
  decompressed-raw: readable as they are, no new dependencies — rendering
  is a later enhancement, not a requirement.
- **Local HTML through the shared converter chain** — the same
  html2text → w3m → lynx chain `fetch_url` uses, the converter named in
  the response; with none installed, `missing_html_converter` asks for
  `app-text/html2text` and returns no raw HTML.
- **The refusals you know** — `not_found`, `special_file`, `is_binary`,
  `invalid_encoding`, `file_too_large`, `invalid_path`, `invalid_chunk`
  for read-window arguments outside their domain, plus
  `missing_html_converter` / `convert_failed` / `missing_dependency` /
  `read_timeout` for the documentation layer.

Reads stay available on protected paths — protection covers mutations,
never reads. The reader is not guarded during synchronization: it serves
whatever absolute path you name, and a sync does not change that contract.

## The flow

```text
get_package_documentation(app-misc/mc)
        |
        v
  sources[]: man /usr/share/man/man1/mc.1.bz2   read_with: read_package_documentation
             doc  /usr/share/doc/mc-4.8.33/…    read_with: read_package_documentation
             upstream  https://mc.example.org/  read_with: fetch_url
             distfile …/mc-4.8.33.tar.xz        read_with: extract_package_source
        |
        v
read_package_documentation("/usr/share/man/man1/mc.1.bz2", mode="head")
        -> format: man-roff, compressed: bz2, lines 1..20
```

The map is thin by design — pointers and facts only; content comes on
request, in chunks, with the format named. That keeps the first call
cheap for an LLM's context and the two-step flow (map → read) the natural
shape.