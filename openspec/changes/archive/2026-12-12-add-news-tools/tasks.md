# Tasks

## 1. Boundary, ADR, and the facade read side

- [x] 1.1 Update `tests/unit/test_portage_boundary.py`: add
  `portage_news.py` to the sanctioned `ADAPTER_FILES` set (design decision
  3). Verify: `uv run pytest tests/unit/test_portage_boundary.py` — all
  tests pass before the new adapter exists yet (the set is an allowlist).
- [x] 1.2 Write `docs/adr/0015-news-write-boundary.md`: news state writes
  go through direct atomic file I/O inside the typed facade — under
  `portage.locks` sidecar locking, with `write_atomic` and
  `apply_secpass_permissions` (root:portage, 0664) — not an eselect or
  emerge subprocess, following the ADR 0009/0010 precedent ("eselect is
  not used"; the ADR 0003 emerge rule targets merge orchestration). Add
  the ADR to the `mkdocs.yml` nav after 0014. Verify: `make doc` builds
  strict and lists ADR 0015.
- [x] 1.3 Create the read side of `src/mcp_gentoo/portage_news.py`: item
  discovery (subdirectories of each configured repository's
  `metadata/news`, non-item files skipped); GLEP 42 parsing and validation
  via `portage.news.NewsItem` under lazy imports (the `portage_read.py`
  pattern); relevance via `NewsItem.isRelevant` with `NewsManager`-style
  profile-path normalization (a missing profile path reports restricted
  items not-relevant with a reason, mirroring `count_unread_news`'
  bail-out); pure Portage-free helpers for entry assembly, newest-first
  sort, and pagination. Unit-test the pure assembly with fake item rows —
  no Portage import in unit tests. Verify: the new unit tests pass;
  `uv run mypy` clean on the module;
  `uv run pytest tests/unit/test_portage_boundary.py` passes with the new
  importer present.
- [x] 1.4 Integration test for the read side in
  `tests/integration/test_news.py`: install a fixture overlay via
  `add_repository_from_url` (local git fixture carrying committed
  `metadata/news` content — a valid multi-language item, an invalid-format
  item, an item without a text file), synchronize it, then `list_news`
  reports every item with repository attribution, read state, and
  relevance; the invalid items are listed with reasons; `read_news`
  returns header fields and body, falls back to English with a reported
  note, and reports `item_not_found` for an unknown name. Verify:
  `uv run pytest tests/integration/test_news.py` passes on the target
  host.

## 2. State mutation core

- [x] 2.1 Implement the pure state-list logic in `portage_news.py`: given
  the current unread and read list contents and the requested marks,
  produce the new list contents and per-item outcomes — move names
  unread→read and read→unread, succeed unchanged when an item is already
  in the target state, report `item_not_found` for names absent from disk
  without blocking the batch (design decision 6); reads ignore stale
  names whose items are gone from disk. Unit-test every outcome form with
  fake list contents — no Portage import. Verify: the new unit tests pass.
- [x] 2.2 Implement the state writes in `portage_news.py`:
  `ensure_dirs` for `/var/lib/gentoo/news` when absent (root:portage,
  0775); `portage.locks.lockfile` on the unread file (the `NewsManager`
  convention) around the read-modify-write of both lists; `write_atomic`
  plus `apply_secpass_permissions` (root, `portage_gid`, 0664); missing
  state files created; the `.skip` file never touched;
  `NewsManager.updateItems` never called (design decisions 2 and 3).
  Verify: `uv run mypy` clean;
  `uv run pytest tests/unit/test_portage_boundary.py` passes.
- [x] 2.3 Integration test for the write side in
  `tests/integration/test_news.py`: mark round-trip on the fixture
  overlay (unread→read→unread), idempotent re-marking, a mixed batch with
  one unknown name reporting `item_not_found` for it while the others
  land; the fixture's state files appear root-owned, portage-grouped,
  mode 0664, and the `.skip` file stays absent or unchanged;
  `count_unread_news` and `count_read_news` match the states `list_news`
  reports and sum to the on-disk items; `eselect news list` (subprocess on
  the target host) reports a marked item as read; clean up the fixture
  overlay and its state files. Verify:
  `uv run pytest tests/integration/test_news.py` passes on the target
  host.

## 3. The tools

- [x] 3.1 Create `src/mcp_gentoo/news.py`: the six handlers
  (`list_news`, `read_news`, `mark_news_read`, `mark_news_unread`,
  `count_unread_news`, `count_read_news`) over the `portage_news.py`
  facade; `guard_during_sync` on all six (design decision 3);
  `offset`/`limit` (default 512) pagination with `total` and deterministic
  newest-first order; the optional relevance filter (omitted yields every
  item); `item_not_found` statuses with reasons; per-item outcomes for the
  mark tools; `TOOL_NAMES` and `register()`. Unit-test the handler
  assembly with the facade faked. Verify: the new unit tests pass;
  `uv run mypy` clean on the module.
- [x] 3.2 Register the tools in `server.py`: `news.register(server)` and
  the module docstring's tool inventory. Verify: `make check` passes
  (install, lint, typecheck, unit tests, doctor).
- [x] 3.3 Write `docs/news.md` — the six news tools: their parameters,
  response shapes, and statuses; the disk-based visibility model; the read
  state's shared files and the ADR 0015 write boundary. Add the page to
  the `mkdocs.yml` nav after Repositories. Verify: `make doc` builds
  strict and lists the page.

## 4. Prompts and docs

- [x] 4.1 Review and update `tests/prompts/`: add `groups/news.md` (the
  existing group format) whose `Covers:` block names all six tools, with
  prompt text exercising listing, reading, and marking; add the four
  state-neutral news tools (`list_news`, `read_news`,
  `count_unread_news`, `count_read_news`) to `read-only.md`'s `Covers:`
  list — they are legal in a read-only run — and keep the two mark tools
  out of it. Verify:
  `uv run pytest tests/unit/test_prompt_coverage.py` — no stale names, no
  gaps.
- [x] 4.2 Append the news-side Portage traps to
  `docs/portage-api-traps.md` (next free trap numbers): `NewsItem.parse`
  logs invalid items through `writemsg_level` (stderr);
  `lockfile(wantnewlockfile=1)` locks a sidecar, not the target file;
  `isRelevant` needs the `NewsManager`-style profile-path normalization;
  `.skip` is emerge's evaluated-once bookkeeping and must stay untouched.
  Verify: `make doc` builds strict.

## 5. Final verification

- [x] 5.1 Run the full gates: `make check` and `make qemu_test`.
  Verify: both exit 0 with the news unit, integration, prompt-coverage,
  and boundary-audit tests all passing.