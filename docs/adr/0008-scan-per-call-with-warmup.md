# 0008. USE-flag tools scan per call, warmed at startup

The USE-flag tools answer tree-wide questions — which packages declare or
reference a flag, which flag names exist — and Portage offers no cheaper
path: there is no reverse IUSE index (`IndexedPortdb` indexes package
*descriptions* for `emerge --search` only) and no API for flag
descriptions at all (traps 9–12 in `docs/portage-api-traps.md`). Measured
on the target host (Portage 3.0.83, network-backed tree), a full scan of
39,613 versions costs **~157 s cold and ~8 s warm** — the difference is
the OS page cache over the metadata files.

This record fixes the operating strategy for those tools:

- **Scan per call.** Every scanning call builds one settings snapshot and
  one tree handle and scans the tree, stateless — the same shape as
  `inspect_package` and `get_dependencies` (design decisions 6/7 of
  `add-package-info`). Results always reflect the tree as of the call.
- **Warm up at startup.** A daemon thread (`src/mcp_gentoo/warmup.py`)
  plain-reads every md5-cache entry and `metadata.xml` into the page
  cache when the server starts, so the first real request runs warm.
  The warm-up is deliberately **plain file I/O**: it takes no Portage
  lock, cannot block a request, and never propagates failures. Warming
  through `aux_get` instead would hold the lock for minutes and block
  every tool at startup — the opposite of the point.
- **Paginate by re-scanning.** Unbounded lists paginate with
  `offset`/`limit` and a `total`; each page is a fresh full scan. Paging
  is the completeness guarantee, not the common path — narrowing with a
  pattern or atom filter first is.

Rejected alternatives, and why:

- **In-process scan index** (fast after the first call) — staleness after
  tree syncs, server state, and invalidation semantics for a benefit the
  warm-up mostly delivers. Revisit only if production latency says so.
- **Early-stop at the result cap** — breaks the exact `total` and the
  all-versions granularity claim, both of which the specs promise.
- **Async batching via `async_aux_get`** — a real wall-time lever
  (the scan is I/O-bound), but it drives Portage internals and needs its
  own spike; kept as a future optimization.
- **Polling / async task protocol** — overkill for a loopback daemon
  whose callers wait; MCP progress notifications cover the "still
  working" signal.

What this commits to, and what it leaves open:

- The lock serialization is accepted: a running scan blocks other tool
  calls. It is bounded by the warm-up in steady state, and the tools are
  for debugging, not high concurrency.
- The specs phrase freshness as "reflects the tree as of its call" — a
  contract a cached index or batched scan could satisfy later **without
  any spec or client change**. The strategy is therefore swappable at the
  implementation layer, which is why it is safe to start stateless.
- The broken-ebuild metadata-phase noise (trap 8) is accepted as bounded
  and documented rather than suppressed by monkeypatching.
