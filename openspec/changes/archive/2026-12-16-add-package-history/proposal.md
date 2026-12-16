# Proposal

## Why

The server installs and removes packages but cannot answer "what happened to
this package on this host?" — when it was installed, updated, removed, or
whether its builds kept failing. That timeline exists nowhere else: the vdb
carries only the current state (one `BUILD_TIME` per installed version;
replaced versions vanish) and Portage exposes no history API (verified for
Portage 3.x — `vartree`/`porttree` are current-state reads only). The single
record is `/var/log/emerge.log`, which `genlop` and `qlop` parse in the CLI
world; as the replacement for aimerge, this server should answer the same
questions natively.

## What Changes

- New capability `package-history` with two read-only tools over the emerge
  log:
  - `package_install_history` — the timeline of merge events (installs and
    updates): every completed merge, plus merge attempts with no recorded
    completion marked `failed: true` (inferred — the log carries no explicit
    build-failure marker; the failure-vs-interruption ambiguity is accepted).
  - `package_uninstall_history` — the timeline of unmerge events (removals):
    every successful unmerge, plus explicit `!!! unmerge FAILURE` events
    marked `failed: true` (exact — no inference).
- Both tools: optional `package` atom parameter (query-conventions grammar;
  no `*` wildcard — omitted means the full history), pagination with
  `offset`/`limit` (default 512)/`total`, entries sorted newest first.
- The log path is resolved from the Portage `EMERGE_LOG_DIR` setting (default
  `/var/log/emerge.log`), never hardcoded; only the current log file is read
  (rotation is out of scope; the response names its source).
- Fast reads, not background jobs: a full pass over the reference host's
  13.7 MB log measures 94 ms; handlers are `async def` with the parse on a
  worker thread, per the project's file-reading pattern.
- New module `package_history.py` registered on the server; docs page and
  README tools section added. No breaking changes.

## Capabilities

### New Capabilities

- `package-history`: the host's package-event timeline — install, update,
  and removal facts read from the emerge log, with failure marking and the
  parsing rules that keep the reading honest about what the log does and
  does not record.

### Modified Capabilities

None. The tools reuse query-conventions exactly as written: the atom grammar
applies unchanged (the `*` wildcard considered during exploration was
dropped — it conflicts with the invalid-atom rule and Portage's own `Atom`
rejects it), and pagination follows the existing offset/limit/total
requirement. No requirement of an existing capability changes.

## Impact

- **Code**: new `src/mcp_gentoo/package_history.py` (parser + tool handlers);
  registration in `server.py`; `docs/package-history.md` + mkdocs nav; README
  tools section between the markers; tests/prompts — a new group tour plus
  the registry-wide Covers updates the coverage test enforces (`global.md`
  carries the full registry, `read-only.md` the read-only set); unit tests
  (parser, pairing, filtering, pagination — fixture-driven, no Portage
  needed) and integration tests (real Portage — the suite runs in the QEMU
  VM).
- **Conventions touched**: Portage access — the `EMERGE_LOG_DIR` setting is
  read through the existing `portage.config` facade (ADR 0003; design
  decision 13's API-vs-subprocess split stays: the log is a plain file, so
  the tool parses it natively — no `genlop`/`qlop` subprocess, no new
  dependency). Logging (ADR 0002), session gate, packaging, deployment, and
  secrets are untouched: both tools are read-only, so they need no active
  session and refuse nothing during a synchronization (the log is not the
  package tree).
- **Environment constraints verified against the target host** (not assumed):
  - The reference log spans March 2022 → December 2026: 148k lines, 13.7 MB;
    marker counts — 15 566 merge starts, 15 193 completions, 13 291 unmerge
    successes, 0 unmerge failures.
  - Build failures have no explicit log marker (verified in the Portage 3.x
    source: the failure message goes to the status display only), so install
    failures are inferred as starts without completions: 373 such events
    across 172 CPVs on the host, spot-checked as genuine (e.g. a package
    retried 26 times before its one success).
  - Pairing by a per-CPV stack (start pushes, completion pops) is robust
    against the concurrent emerge runs the host actually had in 2022 — naive
    run-boundary pairing misattributed 24 events from interleaved runs; the
    stack method leaves 0 orphan completions.
  - The start marker changed format between Portage generations
    (`>>> Emerging` in 2.x, `>>> emerge` in 3.x — verified in
    `_emerge/MergeListItem.py`); the completion marker is stable. The parser
    accepts both start forms.
  - `--pretend`/`--fetchonly` runs write nothing to the log (verified in
    `_emerge/actions.py`), so planning calls leave no trace — correct for a
    history of facts.
  - Runs the daemon itself starts land in the log like any emerge run (the
    runner spawns the real `emerge` as root, satisfying the `secpass >= 1`
    logging condition).