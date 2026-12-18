# Design

## Context

See proposal.md — Why, and the verified FEATURES findings. The state that
shapes this design:

- **Sync machinery** (ADR 0010, `add-repositories` decisions 7–9):
  `handle_sync_repository` (repositories.py) claims the sync through
  `sync_state.try_begin`, `repo_sync.start_sync` spawns `emerge --sync` on a
  background thread (`_run_sync`), and `sync_state.record_finish` records
  per-repository results derived from the aggregate exit code.
  `SyncStatus` is a frozen dataclass in memory (source of truth for the
  running daemon; a PID file only survives restarts to detect orphans).
  `handle_sync_status` shapes the snapshot for polling. The runner owns one
  injectable seam, `_spawn`, which the unit suite replaces so no test needs
  emerge or a network.
- **News adapter** (`add-news-tools`, ADR 0003/0015): `portage_news.count_news
  (repository=None)` counts unread/read per configured repository — disk
  listings plus the two state-list reads, no parsing, no relevance
  evaluation, serialized on `_PORTAGE_LOCK`. Its context builder
  (`_build_news_context`) constructs settings + portdb + vardb, so one call
  costs a few seconds on a cold tree. The module's `portage` imports are
  lazy: it imports cleanly without Portage. Repositories with no items are
  omitted from the counts.
- **Boundary audit** (`tests/unit/test_portage_boundary.py`): exactly the
  facade modules may import `portage`. `repo_sync.py` currently imports no
  Portage at all — "sync is an `emerge` subprocess per ADR 0003".
- **Response conventions** (query-conventions): tools carry a `status` key;
  failure statuses carry an LLM-readable reason; tool output hides nothing.
  `sync_status` is the only tool without a `status` key today.

## Goals / Non-Goals

**Goals:**

- An explicit `status` (`idle`/`running`/`success`/`failed`) on the
  sync_status result, additive — existing fields keep their meaning.
- A frozen unread-news snapshot taken once at sync completion, reported as a
  `news` block on success, shaped for LLM attention.
- Unit-testable without Gentoo or Portage: the news counter goes through the
  same replaceable-seam pattern as `_spawn`.

**Non-Goals:**

- No FEATURES gate (dropped on verified evidence — see proposal).
- No relevance filtering in the snapshot: counting stays a directory scan;
  relevance remains what `list_news` reports per item.
- No changes to the six news tools, their guards, or their payloads.
- No push notifications: the pull model stands — the snapshot is reported
  when the client polls.
- No per-repository news attribution for named syncs: auto-sync targets are
  not attributed per repo anyway (deferred precision in `_derive_results`).
- No make.conf or any new host write: the change is read-only beyond what
  already exists.

## Decisions

### 1. The snapshot is computed once, in the runner thread, after a successful `record_finish`

`_run_sync` records the outcome first (so `success` is visible the moment
`emerge` exits), then — only when every result is ok — counts the news and
records the snapshot. `handle_sync_status` never counts: polling stays a
memory read.

- **Why frozen-at-completion:** the attention signal must survive the
  operator reading the news through eselect between two polls (spec
  scenario), and re-counting per poll would rebuild settings+portdb+vardb
  under `_PORTAGE_LOCK` on every call — seconds each, on the request path.
- **Alternatives:** compute per poll in the handler (fresher, but the signal
  can vanish before the LLM sees it, and the cost lands on every poll);
  compute before `record_finish` and pass it in atomically (no gap, but the
  `success` status would be delayed by the count — seconds on a cold tree).
- **Accepted gap:** a poll landing between `record_finish` and the snapshot
  record sees `completed` without a snapshot. Shaping treats a missing
  snapshot as `unavailable` with an honest reason ("no news snapshot was
  recorded for this sync"); the next poll reports the real block. The window
  is milliseconds wide and the fallback hides nothing.

### 2. New `NewsSnapshot` value in `sync_state`, recorded by a separate step

`sync_state` gains a plain-data `NewsSnapshot` (status
`unread_news`/`no_unread_news`/`unavailable`, `unread_total`, per-repository
rows, reason) and a `record_news` step that attaches it to the tracked
status. `sync_state` stays Portage-free: the runner builds the snapshot from
the facade's result and hands it over.

- **Why a separate step instead of extending `record_finish`:** decision 1
  orders finish-then-count, so the snapshot necessarily arrives as a second
  transition; folding it into `record_finish` would mean counting before the
  outcome is recorded (the rejected alternative above). `record_finish`'s
  contract — results in, phase out, PID file cleared — stays untouched.
- `SyncStatus` is a frozen slots dataclass; the new field is optional with
  a `None` default, appended last, so `_IDLE`, `try_begin`, and the
  `replace()`-based transitions are unaffected. `record_news` is a no-op
  unless the tracked sync actually succeeded, so a stray call cannot attach
  news to a failed or running status.

### 3. The runner reaches news through the `portage_news` facade via an injectable seam

`repo_sync` gains a module-level `_count_news` indirection defaulting to a
thin wrapper over `portage_news.count_news(None)` — the same replacement
pattern as `_spawn`. The wrapper maps the result: ok with
`total_unread > 0` → `unread_news` (rows only for repositories with unread
items, mirroring the adapter's omission rule); ok with zero →
`no_unread_news`; a non-ok facade status or any exception → `unavailable`
with the reason (exceptions logged to stderr per ADR 0002, never raised into
the void — the sync outcome is already recorded).

- **Why the facade, not a direct `portage` import:** ADR 0003 — `portage`
  is imported only by the sanctioned facades; `portage_news` is the news
  boundary and is read-only here (no state lists touched, no scan).
- **Why a seam:** the unit suite must run without Gentoo or Portage (design
  rule); `_count_news` is replaced exactly like `_spawn`. Importing
  `portage_news` at module level is safe on a Portage-less machine — its
  `portage` imports are lazy — and the boundary audit sanctions facade
  imports, so `repo_sync` still imports no `portage` itself. Its docstring
  claim ("nothing here imports Portage") is reworded to say the sync itself
  stays an `emerge` subprocess and only the post-success news count crosses
  the facade.
- **Alternative:** a new `sync_news.py` module — rejected: one wrapper does
  not justify a module, and the seam pattern is already established.

### 4. Count scope: every configured repository, not the sync targets

`count_news(None)` counts all configured repositories with a
`metadata/news` directory.

- **Why:** auto-sync runs with no attributable target set (`_derive_results`
  already carries the aggregate code conservatively), and "what unread news
  is on this host" is exactly what an LLM client should be drawn to — the
  same scope emerge's own notification uses.
- **Alternative:** restrict rows to synced repositories — rejected on the
  attribution ambiguity above; a named overlay sync would then report news
  of the main repo as "not from this sync", which the frozen-snapshot model
  does not track anyway.

### 5. `status` maps from `phase`; `phase` stays

`handle_sync_status` derives `status`: `idle`→`idle`, `running`→`running`,
`completed`→`success`, `failed`→`failed`. Both keys are present; `phase`
keeps its exact values.

- **Why additive:** existing clients (and the prompts) key on `phase`;
  the spec asks for an explicit success status, which is a vocabulary
  mapping, not a new lifecycle.
- **Alternative:** rename `completed`→`success` in place — breaking for no
  gain.

### 6. The `news` block is always present on success, including the quiet cases

Shape: on `status: success` the result carries `news` — `unread_news` with
`unread_total`, `by_repository` (only repositories with unread items), and
an attention-phrased `reason` naming the news tools; `no_unread_news` with
`unread_total: 0` and an empty breakdown; `unavailable` with a reason and no
counts. No `news` key for `running`, `failed`, or `idle`.

- **Why always-present:** a stable response shape is easier for an LLM
  client to branch on than a block that appears only sometimes; the quiet
  case is still information ("the sync brought no news").
- **Why `unavailable` for both failure modes:** the count failing and the
  decision-1 gap are the same observable — a success with no snapshot to
  report — and query-conventions forbids hiding it.

### 7. No FEATURES gate, and no new ADR

The gate was dropped on evidence verified against Portage 3.0.83 on the
target host (details in proposal.md): news files ride the whole-tree sync
regardless of FEATURES; FEATURES=news gates only emerge's discarded
notification; `news` is in the make.globals defaults and FEATURES is
incremental, so the flag is effectively always on. The environment facts
live here and in the proposal — they are findings, not decisions, so no ADR
is added. Nothing load-bearing is architecturally new: the change reuses
the runner/state/handler split, the facade boundary, and the seam pattern
exactly as ADR 0010 and 0003 established them.

## Risks / Trade-offs

- [Poll inside the finish→snapshot gap reports `unavailable`] → honest
  reason; the window is milliseconds; the next poll self-corrects (decision
  1).
- [The count holds `_PORTAGE_LOCK` for seconds right after sync, contending
  with tool calls] → it runs on the daemon's background thread, off every
  request path; the same cost already exists per `count_unread_news` call;
  worst case is one tool call waiting briefly.
- [Daemon shutdown mid-count loses the snapshot] → the tracked status is
  in-memory anyway and resets to `idle` on restart, consistent with
  existing results semantics; nothing to mitigate.
- [Frozen snapshot goes stale — block says `unread_news` after the operator
  read the items] → intended (spec scenario); the `reason` points at the
  news tools, which report live state, and the next sync re-counts.
- [`repo_sync`'s "imports no Portage" character softens] → the sync itself
  remains a subprocess; only the post-success count crosses the sanctioned
  facade; the docstring is reworded and the boundary audit keeps passing
  unchanged.

## Migration Plan

No configuration, deployment, or data migration: the response change is
additive (two new keys, no existing field altered), the snapshot lives only
in memory, and rollback is reverting the code.