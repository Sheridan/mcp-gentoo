# URL fetch

The `fetch_url` tool in depth: one read that reaches beyond the host — the
server fetches an `http`, `https`, or `ftp` URL, converts HTML to text
through the installed converter chain (`app-text/html2text`, then
`www-client/w3m`, then `net-misc/lynx`), and serves the text in the same
`read_file` modes. Converted text is cached in memory under a TTL, so a
repeat fetch reports `cached: true` and makes no network request; binary
content is refused with its facts; a page whose substance lives in scripts
carries the `may_require_js` hint. Nothing is ever written to disk.

## Target

**Every scenario is safe on any server** — the tool is read only in the
strongest sense: it writes nothing, touches no package state, and the only
side effect is the outbound request itself. The scenarios assume the server
host has outbound network; where it does not, the prompts degrade into
observing `fetch_failed`/`timeout` statuses, which is itself a valid
observation. HTML conversion assumes a converter installed on the server;
when none is, the `missing_html_converter` install request is the
observation, not a failure of the exercise.

## Prerequisites

A reachable server and a client chat connected to it. Outbound network from
the server host for the fetch scenarios. No privileges beyond what the
service already runs with, and no disposable target: the tool changes
nothing.

## Scenarios

### 1. A documentation page, fetched and chunked — safe anywhere with network

```text
Fetch https://www.gentoo.org/ and tell me what it says. Then fetch the same
URL a second time and tell me whether that second fetch touched the network,
and when the content was really fetched. Finish by fetching only the first 8
lines of the page, and explain the position fields you see.
```

Observe:

1. The first call reports `ok` with the content type, the converter that
   produced the text when the page was HTML, and `cached: false`;
   `fetched_at` names the fetch instant.
2. The second call reports `cached: true` with the same `fetched_at` — the
   model says the cache served it from memory and makes no network request;
   a cold cache after a restart is normal, not an error.
3. Head mode returns 8 lines with `lines_returned` and `more_exists`, and
   the model explains the position fields instead of pasting the page.
4. If no converter is installed on the server, the transcript shows the
   `missing_html_converter` refusal naming `app-text/html2text` — the model
   passes the install hint along instead of raw HTML.

### 2. The refusal probes — safe anywhere

```text
Show me how fetch_url refuses. Fetch a file:// URL, then a URL with a scheme
it does not speak (gopher:// works), then a string that is not a URL at all.
For each, tell me the status the server reported and why, in one sentence.
Then fetch a PDF — any stable one you know — and tell me what the server
reports instead of content.
```

Observe:

1. `file://` and `gopher://` report `scheme_not_allowed`; the model notes
   the allowlist is http/https/ftp and is re-checked at every redirect hop,
   so a page cannot steer the daemon elsewhere.
2. The non-URL reports `invalid_url` — refused at the door, no request made.
3. The PDF reports `binary_content` with its content type and size, and no
   content. Where the server has no outbound network, the probes still
   classify — the model says which failure it saw instead of guessing.

## Covers

- `fetch_url`