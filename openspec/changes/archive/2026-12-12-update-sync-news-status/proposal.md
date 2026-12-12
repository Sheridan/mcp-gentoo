# Proposal

## Why

The news tools landed after the sync machinery, and the two never met: a
successful `sync_repository` run can pull fresh GLEP 42 news onto the host,
but `sync_status` reports only phases and per-repository exit codes — an LLM
client polling after a sync has no way to learn that unread news arrived, and
no explicit success status to act on. News visibility is the one piece of
post-sync knowledge the daemon already has the adapters to compute
(`portage_news.count_news`), so it belongs in the sync status response.

This change introduces spec-level behavior (not pure tooling): the
`repositories` capability's status-reporting requirement changes, and a new
post-sync news requirement is added.

## What Changes

- `sync_status` gains a top-level `status` field mapped from the tracked
  phase: `idle`, `running`, `success`, `failed` — the explicit success
  status an LLM client can branch on. The existing `phase`, `running`,
  `repositories`, `elapsed`, and `results` fields are unchanged.
- After a **successful** synchronization (phase `completed`, every per-repo
  result ok), the sync runner computes an unread-news snapshot once — via
  the sanctioned `portage_news.count_news` facade, across all configured
  repositories — and records it in the sync state. `sync_status` reports it
  as a `news` block: `unread_news` (with `unread_total` and a per-repository
  breakdown and an attention-phrased reason for the LLM), `no_unread_news`,
  or `unavailable` with a reason when the count could not be taken (tool
  output hides nothing).
- The snapshot is frozen at sync completion, not recomputed per poll: the
  attention signal must not disappear when the operator reads the news
  through eselect between two `sync_status` calls, and polling must stay a
  cheap memory read.
- No `news` block for `running`, `failed`, or `idle` — the news check is a
  post-success step only.
- **Dropped during exploration (no gate):** an earlier draft gated sync on
  the `news` FEATURES flag. Verified against Portage 3.0.83 on the target
  host, the flag does not gate news delivery: the sync modules fetch the
  whole tree including `metadata/news` regardless of FEATURES; FEATURES=news
  only gates emerge's own post-sync news *notification*
  (`_emerge/post_emerge.py::display_news_notification`), whose output this
  daemon discards anyway. FEATURES is an incremental variable and `news` is
  in the make.globals defaults, so the flag is effectively always on unless
  explicitly removed. No FEATURES check, no make.conf write boundary.
- The six news tools are unchanged; prompts under `tests/prompts/` that
  describe `sync_status` behavior get a review task (response-contract
  change).

## Capabilities

### New Capabilities

(none)

### Modified Capabilities

- `repositories`: the "The server reports synchronization status"
  requirement changes — the response carries an explicit `status`
  (`idle`/`running`/`success`/`failed`) and, after a successful
  synchronization, a `news` block reporting the unread-news snapshot taken
  at completion (`unread_news` / `no_unread_news` / `unavailable` with
  counts, breakdown, and reason).

## Impact

- **Code**: `src/mcp_gentoo/sync_state.py` (news snapshot on the tracked
  status, a record step), `src/mcp_gentoo/repo_sync.py` (post-success
  snapshot computation through the facade, with an injectable seam so unit
  tests need no Portage), `src/mcp_gentoo/repositories.py` (`sync_status`
  response shaping).
- **Conventions**: Portage access stays inside the typed facade layer —
  the snapshot goes through `portage_news.count_news` (ADR 0003; no new
  boundary, read-only); all logging stays stderr-only (ADR 0002). No new
  ADR: the change adds no write boundary and no new architecture, it
  reuses sanctioned ones.
- **Specs**: delta for `repositories` only. The `news` capability is not
  touched — the six news tools keep their exact behavior.
- **Tests**: unit coverage for state/runner/handler without Gentoo or
  Portage (design rule); the news counter is replaced at its seam. Prompt
  coverage check per project rules.
- **No** deployment, secrets, packaging, or configuration changes; no new
  tool parameters; no breaking changes to existing fields.