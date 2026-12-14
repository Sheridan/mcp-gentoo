# Design

## Context

See proposal.md — Why. This change completes the documentation-discovery
set and stands on the two earlier changes:

- `add-url-fetch` ships `fetch_url` and the HTML converter chain (decision
  2 of its design: stdin-fed subprocesses, order html2text → w3m → lynx,
  `missing_html_converter` refusal). The chain moves to a shared module
  here; its spec behavior does not change.
- `add-source-extraction` ships the DISTDIR accessor and SRC_URI parsing
  (bare entries, `mirror://`, USE-gated → skipped) that the map's
  distfile category reuses.

Existing patterns: `portage_read.py` parses metadata.xml `<use>` via
stdlib ElementTree (`portage.xml.metadata.parse_metadata_use`);
`portage_files.py` parses vdb CONTENTS; `file_tools.py` defines the
`read_file` mode contract and the multi-tool module pattern
(`_TOOL_HANDLERS` table); `fs_status.py` holds the status vocabulary;
`guard_during_sync` guards tree readers.

Environment evidence (development host, 2026-12-14): 1686 directories
under `/usr/share/doc`; openssh docs and man pages are `.bz2`
(`README.platform.bz2`, `sshd.8.bz2`), info files `.info*.bz2` —
`read_file` alone reports these as binary; `dev-libs/Ice/metadata.xml`
carries `<remote-id type="github">zeroc-ice/ice</remote-id>`; `w3m`
installed, `html2text` not.

## Goals / Non-Goals

**Goals:**

- The map is a thin, self-describing index: metadata and typed pointers
  only, every entry naming the tool that consumes it (`read_with`). An LLM
  understands the response on first read without prompt explanations.
- The reader makes every inventoried source readable in chunks —
  decompression, format naming, converter chain — while keeping `read_file`
  itself untouched.
- Unit-testable without Gentoo or Portage: fabricated vdb CONTENTS,
  metadata.xml fixtures, compressed files in tmp paths, fake converters.

**Non-Goals:**

- No cross-package keyword search ("which packages document X") — a later
  change; the map is per-package.
- No man/info rendering (groff/mandoc) in v1 — raw decompressed roff with
  the format named; rendering is an enhancement, not a dependency.
- No remote content in the reader — URLs belong to `fetch_url`.
- No changes to `read_file`, `filesystem-tools`, or protection rules.

## Decisions

1. **Inventory source: vdb CONTENTS, not filesystem scanning.** CONTENTS
   records exactly what the package installed — ownership is a fact, not a
   name heuristic — and `portage_files.py` already parses it. Classification
   by path prefix: `/usr/share/man/**` → man; `/usr/share/info/*.info*` →
   info; `/usr/share/doc/<pf>` and the `<P>`/`<P>-*` family → doc; other
   recorded `/usr/share` entries → data. Alternative considered: convention
   scans (`/usr/share/doc/<P>*` globs) — rejected as primary: they guess
   ownership and still miss renamed layouts; the reader accepts any path,
   so anything a scan might find remains reachable manually. Recorded
   trade-off: docs owned by a *different* package are not inventoried —
   visible via `list_package_files`, by design.

2. **The map never inlines content.** Entries carry kind, location,
   compression, size, status, and `read_with` — no text. `longdescription`
   and maintainer details are reachable through the metadata.xml pointer;
   remote-ids are the exception because they *are* pointers (derived
   URLs). Rationale: the readability audit measured oversized default
   payloads (inspect_package at 33–40 KB); a thin map keeps the LLM's
   first call cheap and makes the two-step flow (map → read) the natural
   shape.

3. **remote-id → URL mapping.** Known types map deterministically:
   `github` → `https://github.com/<id>`, `gitlab` → `https://gitlab.com/<id>`,
   `sourceforge` → `https://sourceforge.net/projects/<id>`. Unknown types
   and non-URL ids (cpe) are reported verbatim with their type — "output
   hides nothing". The map is a pointer factory; it never fetches the URLs
   (that is `fetch_url`'s job, and keeping the map offline is what makes it
   fast and sync-safe).

4. **Live-ebuild hints by text scan, never by sourcing.** `*_REPO_URI=`
   lines are extracted from the ebuild text (vdb copy first, repository
   ebuild as fallback) with the source line attached as a hint. Sourcing or
   executing ebuilds is arbitrary-code execution and is off the table; a
   regex hint is honest about what it is. `PROPERTIES` already carries the
   live flag via `aux_get`.

5. **Reader is a separate tool; `read_file` stays untouched.** Adding
   decompression to `read_file` would change an established contract
   mid-feature-set (and its spec); the reader instead reuses the *shape*
   of the contract: the line-mode slicing logic (full/head/tail/range,
   position fields, 4096-char line cap) is extracted from `file_tools.py`
   into a shared helper both call — implementation sharing without spec
   change. Alternative: reader re-implements slicing — rejected: two
   copies drift, and the spec requires identical flags.

6. **Decompression: stdlib for gz/bz2/xz, external tool for zstd.**
   `gzip`/`bz2`/`lzma` are stdlib; a `python-zstd` dependency is not
   warranted for a rare format, so zstd goes through `zstd -d -c` when on
   PATH, else `missing_dependency` naming `app-arch/zstd` — the
   explicit-dependency principle from both earlier changes. Detection of
   *content* format (man-roff vs info vs html vs text) uses magic and
   structure first (roff macros `.TH`/`.SH`, info header tag, doctype/html
   sniff), file extension only as a tie-breaker — the spec requires
   content-based detection.

7. **Man roff and info are served raw in v1.** Decompressed roff and info
   text are readable by LLMs without new dependencies; the `format` field
   sets expectations. groff/mandoc rendering stays a later enhancement
   under the same dependency-request principle. Evidence: groff and
   mandoc are present on this host, so an enhancement would not even need
   a new package here — it is optional, not blocking.

8. **Paths: any absolute path, `validate_path` as the gate.** The reader is
   a decompression-aware read, not a map-restricted one: protection covers
   mutations only (filesystem-protection spec), so protected paths remain
   readable, and relative paths are refused with a readable reason. This
   keeps the map a pointer factory rather than an access-control list.

9. **Pagination: offset/limit/total with a smaller default limit.** The
   convention default of 512 entries measured too heavy for LLM context in
   the audit; source entries are small but numerous for big packages, so
   the map's default limit is 100 with guidance in the tool description.
   Deterministic order: by kind, then path/URL.

10. **Module shape: one module, two tools.** `package_documentation.py`
    with the `_TOOL_HANDLERS` shape from `file_tools.py`: a `TOOL_NAMES`
    tuple and a `register()` that adds both handlers, read-only annotated;
    the shared converter module lands with the extraction from
    `url_fetch.py` and keeps its tests green (regression task). The sync
    guard applies to the map only: it reads tree metadata, and
    query-conventions refuse tree readers during a sync. The reader is
    not guarded — it serves any absolute path the caller names, and a
    synchronization does not change that contract (the spec fixes the
    guard on the map alone).

11. **No new configuration section.** The reader reuses `[read_limits]`
    caps; the map's default limit is a code constant documented in the
    tool description. Fewer knobs for an additive, read-only change.

12. **No ADR.** Nothing here changes a load-bearing boundary: protection
    is untouched, the facade pattern is extended not bent, and the
    converter sharing is an internal refactor. Decisions live in this
    document and the capability docs page.

## Risks / Trade-offs

- [CONTENTS misses docs owned by another package or installed out-of-band]
  → The reader accepts any path; `list_package_files` shows full ownership;
  the trade-off is recorded in the docs page, not hidden.
- [Doc directory naming varies (`<pf>`, `<P>`, `<P>-*`, bare `<P>`)] →
  Classification covers the family by prefix; unmatched `/usr/share`
  entries still land in `data` rather than being dropped.
- [remote-id type coverage is incomplete upstream] → Unknown types pass
  through verbatim; adding a mapping later is additive.
- [Regex repo-URI hints can miss unusual ebuild styles] → Hints are labeled
  hints with their source line; the ebuild itself is a map entry the reader
  serves, so the LLM can always look.
- [Converter extraction regresses `fetch_url`] → The shared-module task
  requires the url-fetch unit suite green before the reader builds on it.
- [Large decompressed inputs (big ChangeLogs, multi-MB info files)] →
  `[read_limits]` caps and the mode contract apply post-decompression;
  `file_too_large` semantics mirror `read_file`.
- [bz2/xz decompression memory for hostile files] → Same caps; size is
  reported from the map before any read, so the caller can choose `head`
  mode first.

## Migration Plan

Additive: two new tools, one new shared converter module (refactor of
`url_fetch.py` internals only), facade extensions for metadata.xml.
Rollback: unregister both tools; no data exists to migrate.

## Open Questions

- The map's default limit (100) may be tuned against real host packages
  during implementation — a constant, not a spec value.
- Whether the reader should gain a `list` mode for directories found in
  doc entries — deferred; `list_directory` already covers it.