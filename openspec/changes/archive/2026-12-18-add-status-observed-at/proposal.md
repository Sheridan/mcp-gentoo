# Proposal

## Why

The poll loop into a background run reports only the run's current moment:
`install_status` and friends carry `state`, `current_package`, `phase` — and
nothing about the packages processed *between* polls, which sit minutes apart
and often cover several merges. The history exists on the host (emerge's own
log) and is exposed through `package_install_history` /
`package_uninstall_history` with `since`/`until`/`last` windows, but the
client never uses it, for two reasons:

1. **No server-clock anchor.** "Since the last check" computed on the client's
   clock is subject to clock skew against the log timestamps, which are written
   on the host clock. A window anchored on the wrong clock misses packages or
   pulls noise.
2. **No pointer.** Nothing in the status tools' responses tells the client to
   consult the history tools for the interval, so the loop reports "now" and
   the history silently vanishes.

One related inconsistency surfaced during exploration: `search_status` reports
`started_at`/`finished_at` as raw epoch floats while every other reported
timestamp follows the project's host-local convention (the archived
`local-time-convention` change) — the convention was never completed for that
tool.

## What Changes

- Every status tool — `install_status`, `uninstall_status`, `depclean_status`,
  `sync_status`, `search_status` — carries `observed_at` in **every** response
  state: the server's wall clock at the moment the response was produced,
  rendered through the project's timestamp convention (`timestamps.format_local`:
  host-local ISO-8601 with its UTC offset). The history tools' window parser
  honors an explicit offset and reads a naive value as host-local, so the
  value passes into `since`/`until` losslessly in either form. Additive field —
  not breaking.
- `search_status`'s `started_at`/`finished_at` are normalized from raw epoch
  floats to the same convention — completing the archived `local-time-convention`
  for the one tool it missed. No spec pins that format, so this is
  implementation completion, not a requirement change.
- The `running` payloads of real (non-pretend) runs of `install_status`,
  `uninstall_status`, and `depclean_status` carry a `history_hint` — a
  `next_step`-style guidance string: for more detail on what the run
  processed, call `package_install_history` / `package_uninstall_history`.
  A pretend run merges or unmerges nothing, so its `running` payload carries
  no hint. The hint speaks of the interval's history as a whole, never of a
  single package. Like `next_step`
  on the failed status, it is guidance text, not a spec requirement. The full
  recipe — window on the previous observation's `observed_at`, bootstrap from
  `started_at`, the caveat that the in-progress package may read `failed: true`
  until its completion line lands, and the host-wide scope of the log — lives
  in the tool descriptions and docs, not in the payload.
- Spec-level behavior: **yes** — `observed_at` is a new response-contract
  field, so `skip_specs` does not apply. It is specced as **one shared
  convention** in `query-conventions` (the project's "defined here, not
  restated per tool" pattern, as for the sync refusals), not as five
  per-capability requirements.

Environment facts verified during exploration (in code and specs at current
HEAD, not assumed):

- The timestamp convention is host-local ISO-8601 with UTC offset via the
  shared `timestamps.format_local` helper (archived `local-time-convention`);
  the status and history modules all delegate to it — except `file_search.py`,
  whose job snapshot still passes `time.time()` floats through.
- The history window parser honors an explicit UTC offset and reads a naive
  timestamp as host-local (`package_history.py`), so an `observed_at` value is
  a valid `since`/`until` bound in either rendering.
- The history tools already work during a run, and the `package-history` spec
  already carries the "call during an active build" scenario (an in-progress
  merge may read `failed: true` until its completion line is written) — the
  guidance must teach that reading, not just the tool names.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `query-conventions`: a new requirement — a status tool (one that reports the
  current or most recent state of a background run) carries `observed_at`, the
  server's observation time in the project's timestamp convention, in every
  response state.

## Impact

- **Code**: the five status handlers (`package_install.py`,
  `package_uninstall.py`, `package_depclean.py`, `repositories.py`,
  `file_search.py` — the last also normalizing its job snapshot's timestamps
  and its `not_found` branch); the `history_hint` field on the three package
  status payloads; the three package status tools' docstrings (the SDK takes
  `__doc__` as the tool description) carry the poll-loop recipe and caveats.
- **Docs**: `docs/query-conventions.md` (the convention),
  `docs/package-installation.md`, `docs/package-removal.md`,
  `docs/package-depclean.md` (the poll loop and its caveats), and
  `docs/filesystem-tools.md` (normalized fields, `observed_at`).
- **Tests**: unit coverage for `observed_at` on every handler and state; the
  normalized `search_status` timestamps; the `tests/prompts/` review task —
  response contracts change while tool names stay (verification:
  `tests/unit/test_prompt_coverage.py`).
- **Untouched**: logging, Portage access, packaging, deployment, secrets. No
  tool is added, renamed, or removed, so the README tools section needs no
  regeneration.