# Design

## Context

See proposal.md — Why. Existing patterns this design plugs into:

- `read_file` (`src/mcp_gentoo/file_tools.py`) defines the mode contract the
  new tool mirrors: `full`/`head`/`tail`/`range`, `lines` (default 20),
  `start_line` (1-based), position fields (`lines_returned`, `first_line`,
  `last_line`, `more_before`, `more_exists`), the 4096-char per-line
  truncation, and the `is_binary`/`invalid_encoding`/`file_too_large`
  status vocabulary in `fs_status.py`.
- Tool registration: one module per capability, `register(server)`,
  handler docstring = tool description, `ToolAnnotations(read_only_hint=True)`
  (`package_info.py`, `file_tools.py` are the models).
- Config: `src/mcp_gentoo/config.py` loads `/etc/portage/mcp-gentoo.toml`;
  the committed example is `deployment/config.example.toml`.
- Blocking work runs via `asyncio.to_thread` (file_tools pattern).

Environment evidence (development host, 2026-12-14, verified not assumed):
`w3m` is installed; `html2text`, `lynx`, `pandoc` are not. Python is 3.14.
The converter chain must treat "no html2text" as a normal state.

## Goals / Non-Goals

**Goals:**

- One tool, zero new runtime dependencies, zero disk writes.
- Unit-testable without network access, Gentoo, or Portage: local HTTP
  server fixture plus fake converter executables on a controlled `PATH`.
- LLM-readable responses: classified status on every path, all keys present,
  freshness stated (cache hit/miss + timestamp).

**Non-Goals:**

- No target-host policy (allowlists, private-range filtering). Reachability
  of internal hosts is an administration concern, documented in
  `docs/deployment.md` — explicit project decision, not an oversight.
- No browser rendering, no JavaScript execution (a JS-dependent page is
  flagged, never rendered).
- No disk cache, no persistence across restarts.
- No fetching multiple URLs per call; one URL per invocation.
- No auth, proxy, cookies, or `robots.txt` handling.

## Decisions

1. **stdlib `urllib.request` as the HTTP client.** The project adds PyPI
   dependencies only when load-bearing; `urllib` covers http/https/ftp
   natively. Alternatives `requests`/`httpx` rejected: new dependency for
   capability the stdlib has. Consequence: `urllib`'s automatic redirect
   following must be replaced by a custom redirect handler that re-checks
   the scheme allowlist on every hop and enforces the redirect cap
   (spec: redirect to a disallowed scheme is rejected, never followed).

2. **Converter chain as CLI subprocesses fed through stdin.** Detection is
   `shutil.which` (uniform, no Python-import side effects); input goes in
   via stdin, output out via stdout — no temp files, preserving the
   no-disk-writes promise. Order: `html2text` → `w3m -dump` → `lynx -dump`,
   each with a subprocess timeout and an output cap. The converter actually
   used is reported in the response (`converter` field) — "output hides
   nothing". Alternative considered: a pure-Python `html.parser` stripper —
   rejected because it degrades quality silently; the project's explicit
   decision is a status asking to install `app-text/html2text` instead.
   Subprocess use here does not touch the Portage API-vs-subprocess split
   (design decision 13 of the foundation change): converters are external
   CLI tools by nature, not a Python library.

   Implementation evidence (development host, verified while building):
   `w3m` renders piped HTML only when told the content type — a bare
   `-dump` on a pipe echoes the source verbatim, so the chain calls
   `w3m -dump -T text/html -cols 120`; `lynx` is not installed there, so
   its `/dev/stdin` invocation is best-effort: a converter that fails
   hands over to the next link, and a chain where every installed link
   fails reports `convert_failed` with each failure in the reason.

3. **Content-type decision matrix.** HTTP: `Content-Type` header (with
   charset) decides text vs HTML vs binary. ftp: no headers exist, so the
   URL extension maps to a class (text: `.txt`, `.md`, `.rst`, `.html`,
   `.csv`, …; binary: `.gz`, `.tar`, `.xz`, `.zip`, `.pdf`, images, …),
   and an unknown extension falls through to magic-byte sniffing (`%PDF`,
   `\x1f\x8b`, `PK`, ELF, …). HTML sniffing when the header says only
   `text/*`: leading doctype/tag check.

4. **Cache stores converted text, keyed by the exact URL string.** Caching
   post-conversion output means range reads of the same URL never refetch
   and never re-run the converter. Bounds: TTL (default 300 s) + total byte
   cap (default 32 MiB) with LRU eviction; memory-only, so a cold cache
   after restart is normal. Exact-string keys (no normalization) —
   predictable, and the map/fetch contract in the later documentation
   change passes URLs through verbatim. Trade-off accepted: installing a
   converter later takes effect for a cached URL only after TTL/eviction.

5. **Mode contract mirrors `read_file` exactly** — same parameter names
   (`mode`, `lines`, `start_line`), same defaults (`mode=full`,
   `lines=20`), same position and truncation flags, same 4096-char line cap.
   An LLM that learned `read_file` transfers the knowledge for free; the
   spec requires the same caps and flags, so divergent semantics would be a
   spec violation, not a taste question.

6. **Size cap is enforced on the wire, before conversion.** The transfer
   counts decoded bytes (post-`Content-Encoding` decompression) as they are
   read and aborts past the cap with `too_large` — a cap applied after
   conversion would let a decompression bomb through. The request sends
   `Accept-Encoding: identity` only: wire bytes are then decoded bytes, the
   cap bounds both, and no decompression-bomb surface exists at all.
   (Implementation note: the design once allowed `gzip` alongside; gzip
   would require incremental decompression to keep the cap property exact,
   and buys nothing against a 4 MiB bound — identity only, simpler and
   safer.)

7. **Configuration: new `[fetch]` section** in `mcp-gentoo.toml` with
   defaults applied when absent (the loader's existing pattern):
   `max_bytes` (transfer cap, default 4 MiB — bounded raw input keeps
   converted output and cache entries proportional), `timeout_seconds`
   (default 15), `max_redirects` (default 10), `cache_ttl_seconds`
   (default 300), `cache_max_bytes` (default 32 MiB). Defaults are
   conservative for LLM context size per the readability audit.

8. **`may_require_js` heuristic.** Flag when the HTML exceeds a floor
   (4 KiB) and the converted text is under a ratio (2%) of it. Constants
   fixed in code, not config — the flag is a hint; tuning it is not a
   deployment decision. Phrasing in `reason` says "may require JavaScript",
   never "requires".

9. **No sync guard, read-only annotation.** The tool reads neither the
   package tree nor system state, so `guard_during_sync` does not apply;
   registered with `ToolAnnotations(read_only_hint=True)` like other
   non-mutating tools.

10. **No ADR.** The load-bearing stances (no target-host policy, converters
    are optional CLI tools) are scope boundaries, recorded here and in
    `docs/deployment.md`; they are reversible without rearchitecting,
    unlike ADR-worthy decisions such as the typed Portage facade.

## Risks / Trade-offs

- [Daemon makes outbound network requests] → Explicit administration
  concern: `docs/deployment.md` states that the server fetches arbitrary
  http/https/ftp URLs and that egress filtering is the administrator's
  job. Scheme allowlist is the only project-level bound.
- [Redirect tricks (scheme change, loops, cap)] → Custom redirect handler
  re-checks scheme per hop, caps hops, and reports classified statuses.
- [Converter output varies between w3m/lynx/html2text] → Fixed order makes
  the common case deterministic; the response names the converter used, so
  a quality difference is visible, not silent.
- [Subprocess resolution depends on the daemon's PATH] → The daemon runs
  under systemd with a controlled PATH; converters are resolved per call
  via `shutil.which`, so installing one takes effect without a restart
  (except for cached URLs, see decision 4).
- [ftp is legacy: firewalls, passive mode, no resume] → `fetch_failed`
  carries the underlying error; no retry logic in v1.
- [Memory pressure from cache] → Byte cap + LRU eviction; cache is
  best-effort, eviction is never an error.
- [`may_require_js` false positives] → Phrased as a hint; the converted
  text is still returned, so a wrong flag costs attention, not content.
- [urllib error taxonomy is uneven (ftp vs http)] → Normalized into the
  project's classified statuses at one boundary; tests cover both protocols
  via the local fixture.

## Migration Plan

Additive change: new module, new `[fetch]` config section (defaults apply
when the section is absent), new README row, new docs page. Rollback is
unregistering the tool; no data exists to migrate.

## Open Questions

- Final default numbers (caps, TTL) may be tuned against real host
  packages during implementation — constants in `[fetch]`, not spec values.
  (Resolved for this change: the defaults shipped as designed.)
- The User-Agent string: resolved during implementation —
  `mcp-gentoo/<version>`, the constant `USER_AGENT` in `url_fetch.py`.