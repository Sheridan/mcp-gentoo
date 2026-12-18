# URL fetch

The `fetch_url` tool answers the question the package tools raise but never
answer themselves: **what does this URL say?** A package's `HOMEPAGE`, the
upstream links in its documentation, a bug report — an LLM client that
cannot reach the network itself asks the server instead. The formal
requirements live in the `url-fetch` capability spec; the shared
request/response conventions live in [Query
conventions](query-conventions.md).

The tool is read only in the strongest sense: it fetches, converts, and
serves text, and **never writes to disk** — the cache of converted text
lives in process memory only. It talks to the network, not to Portage; no
package state is read or touched.

## Calling it

| Argument | Meaning |
|---|---|
| `url` | The URL to fetch — `http://`, `https://`, or `ftp://`. Any other scheme is refused. |
| `mode` | `full` (default), `head`, `tail`, or `range` — the same contract as `read_file`. |
| `lines` | The line count for head, tail, and range (at least 1, default 20). |
| `start_line` | The 1-based line a range chunk starts at — required in range mode. |

Text is delivered exactly as `read_file` delivers a file: `full` returns
`content`; the others return `lines` with `lines_returned`, `more_exists`,
and (in range mode) `first_line`/`last_line`/`more_before`. Over-long
lines come back truncated with an explicit `line_truncated` flag. An LLM
that learned `read_file` transfers the knowledge for free.

## What comes back

Every response carries the same keys for every status — `status`,
`reason`, `url`, `final_url`, `mode`, `content`, `lines`, `lines_returned`,
`more_exists`, `line_truncated`, `content_type`, `size_bytes`, `converter`,
`cached`, `fetched_at`, `may_require_js` — so a client can branch on one
token and read the detail from the reason.

```json
{
  "status": "ok",
  "reason": null,
  "url": "https://example.org/README",
  "final_url": "https://example.org/README",
  "mode": "full",
  "content": "# Example\n\n…",
  "lines": null,
  "lines_returned": null,
  "more_exists": false,
  "line_truncated": false,
  "content_type": "text/markdown",
  "size_bytes": 4096,
  "converter": null,
  "cached": false,
  "fetched_at": "2026-12-14T22:30:00+00:00",
  "may_require_js": false
}
```

`size_bytes` is the transfer size of the fetched document; `content_type`
is what the server declared (ftp URLs carry none, so their class comes from
the URL extension and magic bytes). `fetched_at` is the host-local ISO-8601
instant (with its UTC offset) the content was really fetched — a cache hit restates the original
fetch time with `cached: true`.

### HTML is converted, never served raw

HTML goes through an external converter chain — `app-text/html2text`, then
`www-client/w3m`, then `net-misc/lynx` — each run as a subprocess with the
document on stdin, in that order; the first installed converter that
succeeds wins, and the response names it in `converter`. When none of the
three is installed, the response asks for one:

```json
{
  "status": "missing_html_converter",
  "reason": "the content at '…' is HTML, but no converter is installed … install app-text/html2text (www-client/w3m or net-misc/lynx also work) …",
  "content": null
}
```

Raw HTML is never returned as a fallback — a page the daemon cannot
convert is a refusal with an install hint, not a wall of markup. When a
converter is installed but fails (crash, timeout, unreadable output), the
chain hands over to the next link; if every installed link fails, the
response reports `convert_failed` with each failure in the reason.

### Binary is refused with its facts

PDF, images, archives, and anything else the declared content type or the
magic bytes mark as binary comes back as `binary_content` with
`content_type` and `size_bytes` — and no content. A text response that
cannot be decoded in its declared charset (UTF-8 when none is declared)
comes back as `invalid_encoding`, never silently mangled.

### Pages that need JavaScript are flagged, not rendered

The daemon never runs a browser. When a page's converted text is
suspiciously small relative to its HTML (under 2% of a document above
4 KiB), the response carries `may_require_js: true` — a hint that the
page's substance lives in scripts, phrased as a possibility, never a
certainty. The converted text still comes back, whatever it holds.

## Statuses

`ok`; `invalid_url` (not a URL, or no scheme/host); `scheme_not_allowed`
(a scheme outside http/https/ftp — at the door or at a redirect hop, which
is never followed); `fetch_failed` (server error, connection failure — the
reason names the HTTP status or the underlying error); `timeout`;
`too_many_redirects`; `too_large` (the transfer cap, named in the reason);
`binary_content`; `missing_html_converter`; `convert_failed`;
`invalid_encoding`; `invalid_chunk` (the read-window arguments — `mode`,
`lines`, `start_line` — outside the query-conventions domain; no fetch
runs).

## The cache: memory only, bounded, honest

Converted-or-decoded text is cached keyed by the exact URL. A repeat fetch
within `cache_ttl_seconds` is served from memory with `cached: true` and
no network request; an older entry is refetched, never served stale. The
cache is bounded by `cache_max_bytes` with least-recently-used eviction,
lives in process memory only, and is cold after every restart — a miss is
the normal state, not an error. `fetched_at` always names when the content
was really fetched, so a client can tell freshness from a flag.

## Configuration

The `[fetch]` section bounds the tool; every key is a positive integer
count and the defaults are conservative for LLM context size
(`deployment/config.example.toml` documents each):

| Key | Default | Bounds |
|---|---|---|
| `max_bytes` | 4194304 (4 MiB) | The transfer cap, counted on decoded bytes as they are read — past it, `too_large` and no content. |
| `timeout_seconds` | 15 | The per-operation socket timeout: connect and each read wait. |
| `max_redirects` | 10 | The redirect hop cap; every hop re-checks the scheme allowlist. |
| `cache_ttl_seconds` | 300 | The freshness bound of the cache. |
| `cache_max_bytes` | 33554432 (32 MiB) | The total size bound of the cache; over it, LRU eviction. |

## Egress: an administration concern

The daemon makes outbound http/https/ftp requests from the host it runs
on. The project enforces one bound — the scheme allowlist — and no
target policy: which hosts are reachable, and whether private or internal
addresses may be fetched, is decided by the administrator running the
service (firewall, network namespace, or the deployment's own policy).
See [Deployment](deployment.md).