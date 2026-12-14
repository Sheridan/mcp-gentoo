# Proposal

## Why

The code behind a package is usually more informative than its documentation:
docstrings, in-tree READMEs, tests, and build logic answer questions the man
page never does. Today the server can name a package's distfiles (SRC_URI is
already in the inspection metadata) but cannot expose their contents — the
archives stay archives. `extract_package_source` unpacks them so the LLM can
browse the tree with the existing filesystem tools (`list_directory`,
`read_file`, `search_files`).

This is the second of three planned documentation-discovery changes, after
`add-url-fetch` and before `add-package-documentation` (the map and reader,
which will point at what this tool produces).

## What Changes

- New MCP tool `extract_package_source`:
  - Resolves a package atom (version optional) through the typed Portage
    facade and lists its distfiles from SRC_URI. Works for tree-only
    packages — the installed database is not required.
  - When a distfile is absent from DISTDIR, the tool asks portage to
    download it (mechanism decided in design: `emerge --fetchonly`
    subprocess versus the Portage fetch API), so mirrors, Manifest
    verification, and resume come from Portage itself, not from a new
    download path.
  - Extracts each distfile under `/tmp/mcp-gentoo/<pf>/` — a scratch root
    outside any protected path. Format is sniffed by magic bytes
    (tar.gz/tar.bz2/tar.xz/zip); tar extraction uses the stdlib safe
    filter (`filter='data'`, Python 3.12+) and zip extraction guards
    against path traversal. Configured limits bound total extracted bytes
    and file count.
  - Formats needing an external tool that is not installed (e.g. zstd
    without `app-arch/zstd`) report a status asking to install it — the
    same explicit-dependency principle as `fetch_url`'s converter chain.
  - Extraction into a non-empty target directory is idempotent: the
    existing extraction is reported with its path, never silently
    refreshed or overwritten.
  - Every response carries a `cleanup_hint`: the extracted path, its size
    and file count, and an instruction that when the work is done the LLM
    should ask the user for permission and remove the directory with
    `delete_path` (recursive). `/tmp` is also cleared on reboot; the tool
    keeps no server-side state of what it extracted.
  - Guarded during synchronization (it reads the tree) and registered as
    a mutating tool — it is the first tool in this feature set that writes
    to disk.
- Facade extensions: DISTDIR resolution from the Portage configuration and
  distfile listing from SRC_URI inside the sanctioned `portage_*` adapters
  (ADR 0003).
- Configuration: new `[extraction]` section (scratch root, size/file caps,
  download timeout) and its example in `deployment/config.example.toml`.
- README tool table entry, `tests/prompts/` coverage, docs page.

## Capabilities

### New Capabilities

- `package-source-extraction`: resolving a package's distfiles (fetching
  missing ones through Portage), safely unpacking them under a scratch root
  outside protected paths, bounded by configured limits, with idempotent
  targets and an explicit cleanup obligation reported to the caller.

### Modified Capabilities

- None. `filesystem-protection` is respected, not changed: the scratch root
  is outside protected paths, and deletion later goes through the existing
  `delete_path` tool under its own rules. `query-conventions` is followed
  (status vocabulary, atom grammar, sync guard), not changed.

## Impact

- New module `src/mcp_gentoo/package_source_extraction.py`, registered in
  `server.py` `build_server()`; handler docstring is the client-facing tool
  description (existing rule).
- `portage_read.py` / `portage_make_conf.py`: DISTDIR and distfile-listing
  accessors behind the typed facade; all `portage` imports stay lazy and
  serialized (ADR 0003).
- New subprocess surface: the download step invokes Portage tooling
  (`emerge --fetchonly` or equivalent) with a timeout; lock contention with
  a concurrently running emerge is reported, not worked around.
- Filesystem writes under `/tmp/mcp-gentoo/` only — never under protected
  paths; `check_mutation` rules are untouched.
- Configuration: `[extraction]` section — `deployment/config.example.toml`
  and `src/mcp_gentoo/config.py`.
- Docs: new capability page under `docs/` (mkdocs nav), README tool table
  (planned `test_readme_tools.py` gate).
- Conventions touched:
  - Logging: existing logger only; stderr-only rule unchanged (ADR 0002).
  - Portage access: new reads go through the typed facade (ADR 0003); the
    API-vs-subprocess split (foundation design decision 13) is extended to
    the download step — decision recorded in design.md.
  - Deployment: config example updated; secrets, packaging untouched.
- Environment constraints (verified on the development host, 2026-12-14,
  not assumed): the host is Gentoo — `emerge` present at `/usr/bin/emerge`;
  DISTDIR is **not** the default `/usr/portage/distfiles` here (it is
  `/storage/ceph/gentoo/distfiles`), so the DISTDIR path must be resolved
  from the Portage configuration, never hardcoded. Python is 3.14, so the
  stdlib safe-extraction filter is available. `zstd` is installed here, but
  its absence must degrade to a status, as with the fetch converters.