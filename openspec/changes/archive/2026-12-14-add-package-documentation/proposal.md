# Proposal

## Why

Documentation of a Gentoo package is scattered: man pages and info files
under `/usr/share`, a doc directory, `HOMEPAGE` and `remote-id`s in the
tree, the ebuild copy and patches in the vdb, distfiles in DISTDIR. Without
a map, an LLM client guesses paths; and even when it finds them, the common
`.bz2` compression makes most of them binary to `read_file` (verified on
this host: `/usr/share/doc/openssh*/` is entirely `.bz2`, including
`sshd.8.bz2` under man). This change adds the two tools that complete the
documentation-discovery feature set: a map that inventories every source
with typed, LLM-readable pointers, and a reader that serves their content
in chunks.

It is the third and last of the planned changes, deliberately built after
`add-url-fetch` and `add-source-extraction` so the map's pointers are
guaranteed consumable by tools that already exist: `fetch_url` for URLs,
`extract_package_source` for distfiles, `read_package_documentation` for
everything local.

## What Changes

- New read-only MCP tool `get_package_documentation` (the map):
  - Local sources of an installed package are inventoried from the vdb
    CONTENTS records — man pages, info files, `/usr/share/doc/<pf>`, and
    other `/usr/share` entries the package owns. CONTENTS-first: exact
    ownership, no filesystem guessing.
  - Tree metadata: `HOMEPAGE`, upstream URLs derived from metadata.xml
    `<upstream><remote-id>` entries (github/gitlab/sourceforge/cpe — more
    reliable than parsing homepage HTML), and a pointer to the
    metadata.xml file itself; `longdescription` and `maintainer` are
    parsed but surfaced as pointers/structured fields, never as walls of
    inline text.
  - Ebuild artifacts: the vdb ebuild copy, the repository ebuild path, the
    `files/` patch directory, the repository ChangeLog; live ebuilds
    (`PROPERTIES`) additionally get `*_REPO_URI` hints extracted from the
    ebuild text.
  - Distfiles: SRC_URI entries with their existence status in DISTDIR.
  - Every source entry carries kind, path/URL, compression, size, status,
    and a `read_with` hint naming the tool that consumes it — the map is
    self-describing for an LLM on first read and stays thin (content comes
    on request).
  - Tree-only packages return metadata sources with honest not-installed
    statuses for local categories; unknown packages report
    `package_not_found`; invalid atoms follow the query conventions;
    guarded during synchronization; long lists paginate.
- New read-only MCP tool `read_package_documentation` (the reader):
  - Transparent decompression (gz/bz2/xz; zstd without the tool reports a
    dependency status asking to install it), format detection with the
    format named in the response (man-roff, info, html, text).
  - HTML content goes through the same converter chain as `fetch_url`
    (html2text → w3m → lynx, shared component); no converter installed
    reports `missing_html_converter` with an install hint.
  - v1 serves man roff and info files decompressed-raw with their format
    named — readable for LLMs without new dependencies; rendering is a
    later enhancement.
  - Delivery modes mirror `read_file` exactly (`full`/`head`/`tail`/`range`,
    same caps, position and truncation flags); the reader accepts any
    absolute path — reads are never protected — the map's paths are
    pointers, not a whitelist.
- Shared component: the HTML converter chain moves to a module both tools
  use (extracted from the `add-url-fetch` implementation).
- The metadata.xml reader in the Portage facade extends beyond `<use>`
  parsing to remote-ids, longdescription, and maintainers.
- README tool table entries (×2), `tests/prompts/` coverage, docs page.

## Capabilities

### New Capabilities

- `package-documentation`: the documentation map (inventory of a package's
  local, tree, and upstream sources with typed pointers and consuming-tool
  hints) and the documentation reader (decompression-aware, format-named,
  chunked text delivery).

### Modified Capabilities

- None. `query-conventions` is followed, not changed; `url-fetch`'s
  converter behavior is reused as-is by the reader; `filesystem-protection`
  is respected — both tools are reads, and protection never covered reads.

## Impact

- New modules `src/mcp_gentoo/package_documentation.py` (tools) and the
  inventory/reader support code; shared HTML converter extracted from the
  `url_fetch.py` module shipped by `add-url-fetch`.
- `portage_read.py`: metadata.xml parsing extended (remote-ids,
  longdescription, maintainers) beside the existing `<use>` reader; vdb
  CONTENTS parsing reuses `portage_files.py`.
- No new configuration section: the reader reuses the `[read_limits]`
  caps; the map paginates per query conventions with convention defaults.
- Docs: new capability page under `docs/` (mkdocs nav), README tool table
  (planned `test_readme_tools.py` gate), `tests/prompts/` coverage.
- Conventions touched:
  - Logging: existing logger only (ADR 0002 unchanged).
  - Portage access: all new reads through the typed facade, lazy imports,
    `_PORTAGE_LOCK` (ADR 0003).
  - Packaging, deployment, secrets: untouched.
- Environment constraints (verified on the development host, 2026-12-14):
  1686 doc directories under `/usr/share/doc`; openssh's docs and man
  pages are `.bz2`-compressed (`README.platform.bz2`, `sshd.8.bz2`),
  info files likewise (`.info*.bz2`) — confirming `read_file` alone cannot
  serve them; `dev-libs/Ice/metadata.xml` carries
  `<remote-id type="github">`, confirming the remote-id source; `w3m`
  installed, `html2text` not — the converter chain's degrade path is the
  normal path here.