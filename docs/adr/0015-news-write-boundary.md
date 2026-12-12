# 0015. The news write boundary: direct state-file edits, not eselect

News read-state management (the `news` capability of `add-news-tools`)
writes through the typed adapter layer directly: marking an item read or
unread is a move of its name between the two GLEP 42 state lists —
`/var/lib/gentoo/news/news-<repo>.read` and `news-<repo>.unread` — performed
under `portage.locks.lockfile` (the `NewsManager` convention) with
`portage.util.write_atomic` and `apply_secpass_permissions`. No `eselect`
and no `emerge` subprocess is involved in either direction.

This is the "future operation [that] may justify a different boundary"
reserved by [ADR 0003](0003-typed-portage-facade.md), re-reserved by
[ADR 0007](0007-read-write-split-applied.md), and exercised for the third
time after the sets boundary ([ADR 0009](0009-sets-write-boundary.md)) and
the repository boundary ([ADR 0010](0010-repository-write-boundary-and-sync-guard.md)).
Two facts make a subprocess the wrong tool here, verified against Portage
3.x and the eselect news module on the target host:

- **No subprocess can express the operations cleanly.** `eselect news
  read`/`unread` implement exactly the two-list name move, but their output
  is human-oriented and item selection is positional, so driving them
  means parsing formatted listings; `emerge --check-news` counts and
  displays unread news but cannot mark anything, and lives in the private
  `_emerge` package whose automatic news scan is gated by
  `FEATURES="news"`. Depending on eselect would add a third runtime
  boundary for a two-file move, for the reason ADR 0010 already recorded.
- **The stability concern does not apply.** ADR 0003 routed writes through
  emerge because merge orchestration lives in a private module with no
  stability guarantee. The state lists are plain data — one item name per
  line — and Portage's own `NewsManager` writes them with the same public
  utilities this adapter uses, so the writes stay byte-compatible with what
  eselect and emerge read.

What this commits to:

- The write side of the typed facade grows a third sanctioned adapter,
  `src/mcp_gentoo/portage_news.py`; the boundary audit in
  `tests/unit/test_portage_boundary.py` sanctions it alongside
  `portage_read.py`, `portage_sets.py`, `portage_repositories.py`, and
  `portage_files.py`, and a sixth importer still fails the suite.
- The lock is `portage.locks.lockfile` on the unread file, not a
  hand-rolled `flock`: that mechanism locks a sidecar
  (`.portage_lockfile`), so only the same lock serializes this adapter
  against emerge's `NewsManager.updateItems` scan.
- Writes preserve GLEP 42 ownership — root-owned, portage group,
  group-writable (`0664` files, `0775` state directory when created) — so
  `eselect news` observes every change and neither tool trips over the
  other's files.
- The `.skip` bookkeeping file is never touched, and `NewsManager.updateItems`
  is never called from a read path: reads never mutate state, only the mark
  tools write.

Rejected alternatives:

- **`eselect news read`/`unread` per call** — fragile human-oriented
  output, positional item numbering, and a third runtime boundary the
  project has not sanctioned.
- **`emerge --check-news`** — counts and displays only; cannot mark, and
  lives in the private `_emerge` package.
- **A pure-Python writer without Portage imports, repos.conf-style** — it
  cannot take the sidecar lock emerge's scan uses, and would re-implement
  `apply_secpass_permissions` semantics by hand.