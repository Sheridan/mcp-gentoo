# Design

## Context

See proposal.md — Why. The journal today keeps every session as one
directory directly under `<data>/history`, named `YYYY.MM.DD_HH.MM.SS.mmm`,
and `current_session()` — called on every gated mutation — lists and sorts
all of them on each call (`src/mcp_gentoo/session_journal.py`). The session
id is the directory name and is an opaque string everywhere: no module parses
it; one function, `_require_session_dir`, resolves it to a path after a
`fullmatch` grammar check. That check is the only defense against
path traversal — `re.match` anchors only the start, so only `fullmatch`
rejects trailing forms like `2026.12.14_14.30.05.000/../../x`; the unit
suite pins this (`test_session_id_grammar_rejects_traversal`).

Constraints: the capability is not deployed — the maintainer confirmed no
live journal data exists — so no migration or dual-read is needed. The
server is Gentoo-only, so `/` is the only path separator that matters.

## Goals / Non-Goals

**Goals:**

- Bound the per-call directory enumeration: finding the active session must
  not depend on the total number of sessions ever recorded.
- Keep every existing guarantee: liveness semantics, the traversal
  defense, restart adoption, chronological id order.

**Non-Goals:**

- No migration, dual-read, or compatibility layer for flat journals.
- No change to the gate, recording, comments, or reading-tool behavior.
- No retention or pruning policy for old sessions (out of scope, as today).

## Decisions

### 1. Two-level nesting `<YYYY.MM.DD>/<HH.MM.SS.mmm>`; the id is the relative path

The session id becomes `2026.12.15/09.14.23.456` — the path relative to the
journal root, with one slash. The journal root itself stays `<data>/history`.

Alternatives considered:

- **Flat id, nested storage** — keep the id `YYYY.MM.DD_HH.MM.SS.mmm` and
  resolve it by splitting on `_`. Smaller blast radius (external contract
  untouched), but the id no longer names a real path and the mapping is a
  second convention to maintain. The maintainer chose the slash form: the
  id literally is the path.
- **Year level too** (`YYYY/YYYY.MM.DD/...`) — rejected: a date directory
  holds at most a day's sessions; a third level adds walk depth without
  bounding anything new.
- **Pointer file naming the latest session** — rejected: liveness derives
  from the journal alone (ADR 0021); a pointer is extra state that can go
  stale and would need its own crash-consistency story.

### 2. Grammar: `\d{4}\.\d{2}\.\d{2}/\d{2}\.\d{2}\.\d{2}\.\d{3}`, still `fullmatch`

Exactly one slash separates two fixed-width components. `fullmatch` keeps
rejecting every deviation — `..`-forms, absolute paths, `a/b/c`, trailing
junk — before the filesystem is consulted, so the traversal defense is
unchanged in strength. The grammar check stays the single resolution point:
`_require_session_dir` remains the only place a session string becomes a
path, and `root / id` with a grammar-matched id can only land inside the
journal root (the first character is a digit, so no absolute-path takeover
by pathlib either).

### 3. Active-session lookup walks day directories backwards

`current_session()` lists the root's date directories in reverse, takes the
first that holds at least one grammar-matching session leaf, then the newest
leaf inside it. Enumerating the root costs the number of days (bounded,
≤365/year); the leaf scan costs one day's sessions. The backward walk until
a match exists is deliberate: an empty date directory can only appear
through manual cleanup, and stopping at the first empty one would report no
active session while an older day still holds the most recent session — the
flat layout has no such hole because every directory is a session.

Alternative: sort all leaves globally — rejected, that is exactly the
unbounded enumeration this change removes. The full-index readers
(`session_infos`, `iter_session_ids`) still walk everything; they answer
"list the journal", are inherently O(all sessions), and are paginated
downstream.

### 4. Ids are relative paths end to end

`current_session`, `SessionMeta.session`, `session_infos`, and
`iter_session_ids` carry the relative path (`2026.12.15/09.14.23.456`)
instead of `path.name`; the active-session comparison in `session_infos`
compares relative paths, not leaf names. Tool responses, the
`session_already_active` reason, and logs carry the same string — one
representation, no translation layer.

### 5. Date directories are created on demand, root-only

`start_session` creates the leaf with `mkdir(parents=True)` under the
journal lock, at `DATA_DIR_MODE` like today; the bump loop for a taken name
(recomputed from the bumped time) crosses midnight naturally. No startup
migration or pre-creation of date directories.

### 6. ADR 0021 is amended in place, not superseded

The ADR's liveness bullet names the flat format `YYYY.MM.DD_HH.MM.SS.mmm`.
The change is not deployed, so no external consumer depends on the old
wording; editing the bullet keeps one authoritative ADR. A superseding ADR
would be noise for a pre-deployment correction.

## Risks / Trade-offs

- **[Future code resolves a session id without the grammar check]** →
  mitigation: `_require_session_dir` stays the single resolution point; the
  module docstring says so; the traversal test grows slash-form cases
  (`a/b` becomes valid, `a/b/c`, `/abs`, `..`-forms stay rejected).
- **[An empty date directory breaks "most recent" semantics]** →
  mitigation: decision 3's backward walk to the first date directory holding
  a grammar-matching leaf.
- **[Rollback after deployment orphans nested sessions]** → not a live
  risk: the capability is not deployed, so rollback is a clean revert; old
  code simply ignores grammar-nonmatching directories (stray-directory
  rule), it does not corrupt them.
- **[DST fall-back can name two sessions with the same local time]** →
  pre-existing: the flat format has the same ambiguity; the bump loop keeps
  names unique. No regression.

## Migration Plan

None — the capability is not deployed (verified with the maintainer).
Development journals in the flat format are disposable; the grammar filter
ignores them rather than misreading them.