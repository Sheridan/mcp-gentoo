# Proposal

## Why

The journal keeps every session as one directory directly under `<data>/history`, and `current_session()` — called on every gated mutation — lists and sorts all of them each time. Under frequent MCP use the flat directory grows without bound, so every mutation pays for enumerating the whole journal history. Nesting sessions one level deeper (`<date>/<time>`) bounds each directory listing to a single day's sessions.

## What Changes

- Session directories move from flat `<data>/history/YYYY.MM.DD_HH.MM.SS.mmm/` to nested `<data>/history/YYYY.MM.DD/HH.MM.SS.mmm/`.
- **BREAKING** (pre-deployment): the session id changes from the flat directory name `YYYY.MM.DD_HH.MM.SS.mmm` to the two-component relative path `YYYY.MM.DD/HH.MM.SS.mmm`. The id flows through `start_session`'s result and back into `close_session`, `add_session_comment`, `get_session_record`, `get_session_meta`, `get_session_comment`, and `list_sessions`.
- The session-id grammar (`_SESSION_NAME_RE`) is extended to exactly two dot-separated date components, a slash, and the time components; `fullmatch` keeps rejecting every path-traversal form before the filesystem is consulted.
- No migration of existing journals: the capability is not deployed yet (verified with the maintainer — no live `/var/lib/mcp-gentoo/history` data exists), so there is nothing to move.
- No spec-level behavior changes beyond the naming/liveness wording: the gate, liveness semantics, recording, comments, and reading tools are unchanged. The change introduces spec-level behavior (the `session-history` requirements name the directory format), so specs are not skipped.

## Capabilities

### New Capabilities

(none)

### Modified Capabilities

- `session-history`: the `start_session` requirement names the flat directory format and the chronological-sort scenario; both change to the nested `<date>/<time>` layout with the slash-containing id. The liveness requirement's "most recent session directory by name" becomes "most recent by id path" — same semantics, new wording.

## Impact

- **Code**: `src/mcp_gentoo/session_journal.py` — `_session_name`, `_SESSION_NAME_RE`, `_session_dirs`, `_require_session_dir`, `start_session`, `current_session`, `session_infos`, `iter_session_ids`, `_read_meta`/`SessionMeta`.
- **Tests**: `tests/unit/test_session_journal.py` — grammar cases (`a/b` becomes valid; add `a/b/c`, `/abs`, `..`-forms), naming, sorting, liveness, and id-shape assertions.
- **Tool contracts and prompts**: the id shape in tool results changes; `tests/prompts/` Covers blocks and prompt text need review (per the change rules), plus any tool schema description text mentioning the id format.
- **Docs**: `docs/session-history.md` (layout diagram, naming bullet); ADR 0021 decision bullet on sortable directory names — amended in place, no new ADR (the change is not deployed, so a superseding ADR would be noise).
- **Conventions untouched**: logging, Portage access, packaging, deployment, and secrets are unaffected. The journal root path, data-directory configuration, and filesystem protection are unchanged — only the layout beneath `history/` changes.