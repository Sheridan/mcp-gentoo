# Design

## Context

See proposal.md — Why, and its "Environment constraints (verified on the
target host)" section. Facts that shape the approach beyond the proposal:

- `portage_read.py` is the only shipped module that imports `portage`, via
  lazy imports inside its builder functions (ADR 0003). Feature areas pair
  a tools module with a facade module: `package_sets.py` + `portage_sets.py`,
  `repositories.py` + `portage_repositories.py`, `repos_conf.py` for
  repos.conf writes.
- Tree-reading tools refuse during sync through the `guard_during_sync`
  decorator in `sync_guard.py` (used by `package_search.py`,
  `repositories.py`), reporting `sync_in_progress`.
- `portage.news` (public) offers `NewsItem` (GLEP 42 parse, `isValid`,
  `isRelevant`), `NewsManager` (unread counts; `updateItems` writes state),
  and `count_unread_news`. There is no public mark-read/unread API; the
  scan that fills `.unread` runs inside the private `_emerge` package,
  gated by `FEATURES="news"`.
- eselect's `news` module implements marking as moves between the two
  name lists and writes them with `chgrp portage` + `chmod 664`;
  `NewsManager.updateItems` writes with `lockfile`, `write_atomic`, and
  `apply_secpass_permissions`. Existing host state files are
  `root:portage`, mode 664; the state directory is `root:portage`, mode
  775.
- The boundary audit `tests/unit/test_portage_boundary.py` sanctions
  exactly four Portage importers — `portage_read.py`, `portage_sets.py`,
  `portage_repositories.py`, `portage_files.py`; a fifth fails the suite.
  Write boundaries have earned dedicated ADRs twice — 0009 (sets) and 0010
  (repositories); 0010 also records "eselect is not used" where a
  subprocess would add an unsanctioned boundary.
- `portage.locks.lockfile` with `wantnewlockfile=1` locks a sidecar
  (`.portage_lockfile`), not the target file, so a hand-rolled `flock` on a
  state file would not serialize against `NewsManager.updateItems` — only
  the same mechanism does.
- `emerge --check-news` counts and displays unread news but lives in the
  private `_emerge` package and cannot mark anything; `emerge --sync`
  itself does not scan — the automatic scan runs in `post_emerge`, gated by
  `FEATURES="news"`.

## Goals / Non-Goals

**Goals:**

- Expose GLEP 42 news browsing and read-state management whose state is
  byte-compatible with what eselect and emerge read and write.
- Keep every `portage` import inside the facade layer; unit tests stay
  independent of Gentoo and Portage.
- Reads never mutate state; only the mark tools write.

**Non-Goals:**

- Notifications or emerge-style "IMPORTANT: N news items" display; the
  count tools report numbers, clients decide.
- Purging the read list (eselect `purge`), news synchronization between
  machines, or writing the `.skip` bookkeeping file.
- Locale auto-detection: the daemon has no meaningful user locale; the
  language is an explicit parameter defaulting to English.
- Changing any existing repository, sync, or filesystem-tool behavior.

## Decisions

### 1. Disk-based visibility; read state derived from the `.read` list

The listing is the subdirectories of each repository's `metadata/news`;
an item is read iff its name is in `news-<repo>.read`, unread otherwise.
Evidence: eselect's `find_items` reads only the two state lists, so an
item invisible to a scan (never scanned, or filtered out as irrelevant)
would be invisible here too under the mirror model — and the scan lives in
the private `_emerge` package, so its freshness is not ours to control
(verified on the target host).

Alternatives considered: mirror eselect's lists exactly (rejected —
visibility depends on someone having run a scan; hides unscanned and
irrelevant items); base "unread" on the `.unread` list (rejected — the
same scan-freshness problem, plus `.skip` bookkeeping leaks into the model).

### 2. State writes through a new sanctioned facade adapter — no eselect, no emerge, recorded in ADR 0015

Marking is reimplemented in a new typed-facade adapter `portage_news.py`:
read both lists, move names, write atomically — under `portage.locks`
locking, with `write_atomic` and `apply_secpass_permissions`. This follows
the ADR 0009/0010 pattern: a write boundary that is neither merge
orchestration nor a plain configuration edit earns a short dedicated ADR,
so this change adds ADR 0015. Evidence: eselect's logic is exactly two
file rewrites; its output is human-oriented and item selection is
positional, so parsing it would be fragile. The lock must be
`portage.locks.lockfile` on the unread file (the `NewsManager`
convention): that mechanism locks a sidecar lockfile, so a hand-rolled
`flock` on the state file would not serialize against emerge's scan.
ADR 0003's "writes go through the emerge subprocess" rule is scoped to
merge operations ("install, remove, sync"); news state has no
orchestration, and Portage's own public utilities — what `NewsManager`
itself uses — guarantee byte-compatible writes. The new importer joins the
sanctioned set in `tests/unit/test_portage_boundary.py` in the same
change, or the suite fails.

Alternatives considered: shell out to `eselect news read/unread`
(rejected — fragile human output, positional item numbering, a third
runtime boundary the project has not sanctioned, mirroring ADR 0010's
reasoning); `emerge --check-news` (rejected — counts and displays only,
cannot mark, and lives in the private `_emerge` package); a pure-Python
writer without portage imports, repos.conf-style (rejected — it cannot
take the sidecar lock emerge's scan uses, and would re-implement
`apply_secpass_permissions` semantics by hand).

### 3. New facade module `portage_news.py`; tools module `news.py`

Follows the house pairing. `portage_news.py` owns: item discovery across
repositories; GLEP 42 parsing/validation and relevance through
`portage.news.NewsItem`; reading and mutating the state lists with
`lockfile` (on the unread file, the way `NewsManager` locks),
`write_atomic`, `apply_secpass_permissions` (root, `portage_gid`, mode
0664 per GLEP 42 and the existing host files), and `ensure_dirs` for the
state directory when absent (root:portage, 0775, matching the observed
host). `news.py` owns handlers, result assembly, and registration, with
`guard_during_sync` on all six tools (they read tree data; marking stats
item existence under the tree too — one uniform rule beats three).

The read path never calls `NewsManager.updateItems`: that method writes
state as a side effect and needs write privileges; model B does not need
it. Relevance uses `NewsItem.isRelevant` with the active profile path,
mirroring `NewsManager`'s profile normalization.

Alternative considered: extending `portage_read.py` (rejected — it is the
read-only dbapi facade; state mutation does not belong there, and
`repos_conf.py`/`portage_sets.py` show the per-area facade pattern).

### 4. Relevance computed per call, per page

`NewsItem.isRelevant` is public and implements the `Display-If-*`
semantics identically to emerge; reimplementing them would risk silent
divergence (atom validation, profile fnmatch, `vardb.match`). Relevance is
computed only for the items a call returns — the whole set only when the
relevance filter is requested. No caching: relevance changes as packages
are installed or the profile changes, and item counts are bounded.

### 5. Counts are disk-based, deliberately not portage's same-named count

`count_unread_news` here counts on-disk items absent from the `.read`
list; `portage.news.count_unread_news` counts relevant `.unread` entries
after a scan. The disk-based definition keeps the counts consistent with
`list_news` and makes unread + read = total on disk per repository. The
name collision with the portage function is acknowledged; the facade
module is the only place that knows about both.

### 6. Marking is idempotent with per-item outcomes

An item already in the target state succeeds unchanged; an item absent
from disk fails with `item_not_found` without blocking the batch.
Evidence: eselect's batch loop already continues past unknown items with a
warning, so per-item outcomes match its behavior while remaining
parseable. Alternative: fail the whole call on the first unknown item
(rejected — agents benefit from partial progress plus a precise report).

### 7. Invalid items surface, never crash or hide

Items that fail GLEP 42 validation are listed and counted with the reason
(spec), and `read_news` serves their text with the reason. `NewsItem.parse`
additionally logs "!!! Invalid news item" through portage's own
`writemsg_level`; that stderr output is accepted as portage's error
reporting in an otherwise stderr-only daemon (ADR 0002).

## Risks / Trade-offs

- [Repeated stderr noise from `NewsItem.parse` on a host with invalid
  items] → the tool result carries the reason per item, so no client
  depends on the log; noise is confined to genuinely invalid items and
  journald collects it.
- [Concurrent eselect during a mark call] → eselect does not lock its
  lists, so a last-writer-wins window exists; our writes are atomic (no
  corruption) and esselect is human-driven, so the window is accepted.
  Our own writes serialize against emerge's scan via the unread-file lock.
- [Missing or invalid active profile path] → profile-restricted items
  cannot be evaluated; the tool reports them not-relevant with a reason,
  mirroring portage's own bail-out in `count_unread_news`.
- [The `.read` list grows without bound] → stale names (items removed by
  sync) are ignored by listing and counting; eselect `purge` remains
  available for hosts that want to prune.
- [Relevance flag diverges from emerge's notification gating
  (`FEATURES="news"`)] → accepted: we report relevance, never notify; the
  flag describes the item's restrictions, not emerge's alerting.
- [Boundary audit fails if the adapter and its sanction ship apart] → the
  tasks order the audit update with the adapter's creation; both verify
  `uv run pytest tests/unit/test_portage_boundary.py`.

## Migration Plan

None: a new capability that adds tools. No configuration, data, or
existing-tool behavior changes; rollback is reverting the change.