# Proposal

## Why

The `read_file` mode-contract response envelope is restated in every
in-memory handler (issue #8): `url_fetch.py::_base_shape`,
`package_documentation.py` (the `handle_read_package_documentation` shape
and `_read_doc_sync`'s `base` — two copies in one file), and
`session_history.py::handle_get_session_comment`. Each seeds the same five
mode keys (`content`, `lines`, `lines_returned`, `more_exists`,
`line_truncated`), adds the same three range keys when `mode == "range"`,
resolves an omitted `lines` from the configured default, and runs
`require_read_window` with the same bare-refusal return.

The slicing core is shared (`text_modes.slice_text`) everywhere except
`get_session_comment`, which re-implements the slicing inline — and drifts
from the contract it promises: no per-line truncation (no `line_truncated`
key at all), `lines_returned` reports the comment file's total line count
in full mode where `read_file` reports `null`, and a range start past the
end reports `first_line: null` where `read_file` and `slice_text` report
`start_line`. The handler's own docstring already promises "the
``read_file`` content conventions, so a comment reads exactly like the
files the host carries" — the implementation does not keep that promise.

## What Changes

- Add two helpers to `text_modes.py` (the contract's stated home):
  - `mode_shape(mode)` — seeds the mode-fragment envelope: the five base
    keys, plus `first_line`/`last_line`/`more_before` in range mode.
  - `resolve_read_window(mode, lines, start_line)` — bundles the preamble:
    resolves an omitted `lines` from the configured default and runs
    `require_read_window`, returning `(resolved_lines, refusal | None)`.
- Re-plumb the three in-memory consumers onto both helpers: `url_fetch`,
  `package_documentation` (handler and `_read_doc_sync` through one private
  `_reader_shape`), `session_history`. The bare `invalid_chunk` refusal
  (no shape keys) stays exactly as today in every handler.
- `get_session_comment` switches its inline slicing to `slice_text`,
  aligning its response with the read tool's contract. Observable deltas —
  all toward the contract the docstring already promises:
  - the `line_truncated` key is added (every status), and over-long comment
    lines are now truncated at the configured per-line cap instead of
    passing through whole;
  - full mode: `lines_returned` becomes `null` (was: the comment file's
    total line count);
  - a range start past the end: `first_line` becomes `start_line` (was:
    `null`) and `reason` carries the shared wording;
  - `fetch_url` and `read_package_documentation` responses keep every key
    and value (a range-mode key may shift position inside the JSON object;
    key order carries no meaning).
- Update `get_session_comment`'s docstring — the client-facing tool
  description: the Returns section gains `line_truncated`, and the mode
  paragraph gains the over-long-lines sentence its sibling tools carry.

No spec-level behaviour changes: pure refactor plus drift fix,
`skip_specs: true`. The session-history requirement is not altered — it
already describes `get_session_comment` as supporting "the read tool's
content modes", and this change makes the implementation match that text;
no spec pins the envelope fields (checked `session-history`,
`query-conventions`, `filesystem-tools`, `url-fetch`,
`package-documentation`). No MCP tool is added, renamed, or removed; one
tool's response contract changes slightly, so the prompts-review task of
the project rules applies.

## Capabilities

### New Capabilities

None — pure refactor and drift fix. The change sets `skip_specs: true` in
its `.openspec.yaml`; specs describe behaviour, and no requirement text
changes.

### Modified Capabilities

None.

## Impact

- **Code**: `src/mcp_gentoo/text_modes.py` (two helpers; imports
  `require_read_window` from `query_args` — one direction, no cycle:
  `query_args` imports nothing from the project),
  `src/mcp_gentoo/url_fetch.py`,
  `src/mcp_gentoo/package_documentation.py`,
  `src/mcp_gentoo/session_history.py` (plus its client-facing docstring).
  `file_tools.py::read_file` is untouched per the issue's constraint — its
  streaming implementation is not re-plumbed through an in-memory helper.
- **Tests**: `tests/unit/test_text_modes.py` (new-helper tests),
  `tests/unit/test_session_history.py` (alignment deltas: full-mode
  `lines_returned`, truncation coverage); `test_url_fetch.py` and
  `test_package_documentation.py` are the regression gate — their
  key-set and value assertions must pass unchanged.
- **Prompts**: `tests/prompts/` reviewed per the project rules
  (response-contract change); the existing wording ("the read tool's
  modes") stays true. Verification:
  `tests/unit/test_prompt_coverage.py`.
- **Conventions**: logging — untouched. Portage access — untouched (no
  touched module imports Portage). Packaging, deployment, secrets —
  untouched. No new config keys: the truncation cap and the default line
  count are the existing `[read_limits]` values (ADR 0033).
- **Environment**: no new constraints — the helpers are pure Python with
  no Gentoo or Portage dependency, so the unit tests stay host-runnable
  (the design rule). The QEMU integration tier runs because runtime
  behaviour is touched (precedent: issues #1 and #9); the golden image is
  present on the target host (`.qemu/golden.qcow2` verified).
