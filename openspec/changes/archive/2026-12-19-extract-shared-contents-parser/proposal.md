# Proposal

## Why

Two modules parse Portage `CONTENTS` entry lines with identical logic
(issue #9): `portage_config_updates.py::_parse_record` and
`portage_files.py::_parse_contents_line` implement the same line grammar —
kind split, `obj`'s two trailing fixed fields split off the right, `sym`'s
`" -> "` partition with the legacy stat-tuple detection — and the
config-updates docstring itself calls its copy a mirror. The subtle
tuple-vs-mtime disambiguation lives in two places, so any grammar fix or
drift must be applied twice and can silently diverge.

## What Changes

- Promote `portage_files._parse_contents_line` to the public single-line
  parser `parse_contents_line(line) -> ContentsEntry | None`, and extend
  `ContentsEntry` with an `md5: str | None = None` field so one neutral
  record carries kind/path/target/md5 (field added after `target`, so
  positional construction stays valid).
- Delete `portage_config_updates.py::_parse_record` and its `_CONTENT_KINDS`
  copy; `owners_from_contents` consumes the shared parser and adapts each
  entry to `OwnedRecord`, filtering the config-claim kinds (`obj`/`sym`).
- Preserve both modules' observable behaviour exactly: the legacy
  stat-tuple detection (parenthesis-based, not space-split) moves verbatim;
  the per-module body loops stay, so `portage_files` keeps logging malformed
  lines to stderr while the owner lookup keeps skipping them silently.
- Update the grammar unit tests to the shared record shape (the `obj`
  assertions in `test_portage_files.py` gain the recovered md5).

No spec-level behaviour changes: pure refactor, `skip_specs: true`. No MCP
tool is added, renamed, or removed, and no tool's arguments or response
contract change, so no prompts/README tasks apply.

## Capabilities

### New Capabilities

None — pure refactor. The `CONTENTS` grammar is an internal implementation
detail no spec describes (checked `package-files` and
`config-file-updates`); the change sets `skip_specs: true` in its
`.openspec.yaml`.

### Modified Capabilities

None.

## Impact

- **Code**: `src/mcp_gentoo/portage_files.py` (parser promotion, record
  field), `src/mcp_gentoo/portage_config_updates.py` (consume the shared
  parser). `package_documentation.py` consumes `ContentsEntry` through
  `portage_files.installed_records` — untouched (additive field).
- **Tests**: `tests/unit/test_portage_files.py` (expected values; the
  parser import becomes the public name); `test_portage_config_updates.py`
  covers the pure core via `owners_from_contents` and needs no change.
- **Docs**: `docs/portage-api-traps.md` trap 22 names `parse_contents` in
  `portage_files.py` — still true; the change adds one sentence that the
  grammar is shared with the config-updates owner lookup. No new module, so
  `docs/api-reference.md` is unchanged.
- **Conventions**: logging — the per-module malformed-line policy is
  preserved (portage_files warns, owner lookup silent). Portage access —
  untouched: both adapters keep reading the vdb through `portage_read`
  builders under `_PORTAGE_LOCK`. No packaging, deployment, or secrets
  impact.
- **Environment**: no new constraints. The grammar was verified against
  `dblink._contents_re` (Portage 3.0.83) and the target host's 2172
  `CONTENTS` files; the change moves that code without touching the
  verification.