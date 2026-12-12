# Proposal

## Why

Gentoo repositories carry GLEP 42 news under `metadata/news/`: upgrade
instructions, migrations, and security notes that arrive with every tree
sync. Today the only readers are `eselect news` and emerge's end-of-run
notification, both human-facing; an MCP client cannot list the items, read
their bodies, or manage the read state that lives in
`/var/lib/gentoo/news/news-<repo>.read|.unread`. The state is two plain
name lists and marking an item read or unread is a move between them — the
logic eselect performs has no public Portage API, so the server can own it
directly (verified against the target host: `portage/news.py` exposes
`NewsManager`, `NewsItem`, and `count_unread_news`, but no mark-read
operation; the scan that fills `.unread` runs inside the private `_emerge`
package, gated by `FEATURES="news"`). This change introduces spec-level
behavior (a new capability); it is not pure tooling.

## What Changes

- Add six MCP tools: `list_news` (every news item on disk across configured
  repositories, with read state and a relevance flag), `read_news` (parsed
  GLEP 42 header plus body of one item), `mark_news_read` and
  `mark_news_unread` (move items between the state lists),
  `count_unread_news` and `count_read_news` (per-repository and total
  counts).
- Visibility model: everything present in a repository's `metadata/news/`
  directory. An item is **read** when its name appears in that repository's
  `news-<repo>.read` list and **unread** otherwise. Items in a state list
  whose files no longer exist on disk are not listed; marking an item that
  is not on disk is an error.
- Relevance is a per-item flag computed from the GLEP 42 `Display-If-*`
  restrictions against the installed set, profile, and arch — reported, not
  enforced: the tools never filter an item out of the result set on their
  own (omitted filters yield the full set, per query-conventions).
- Read-state mutations go through the typed facade against the same state
  files eselect uses (atomic writes, Portage locking, GLEP 42 ownership
  `root:portage`, group-writable), with no `eselect` subprocess and no
  dependency on emerge's private news scan.
- No notification display: emerge's "IMPORTANT: N news items" flow is out
  of scope; the count tools expose the numbers, clients decide what to do
  with them.

## Capabilities

### New Capabilities

- `news`: reading GLEP 42 news items from every configured repository and
  managing their per-item read/unread state in the shared Gentoo news
  state files.

### Modified Capabilities

None. The news tools follow `query-conventions` (pagination,
`sync_in_progress` refusal, hides-nothing output) and the
authorization model (one credential covers read and write alike) without
changing their requirements; repository behavior is unchanged.

## Environment constraints (verified on the target host)

- News content lives at `<repo location>/metadata/news/<item>/` with one
  `<item>.<lang>.txt` file per language (GLEP 42 format 1.x/2.0: a header
  of `Title`/`Author`/`Posted`/`Revision`/`News-Item-Format`/`Display-If-*`
  fields, a blank line, then the body).
- Read state lives outside the repositories, in `/var/lib/gentoo/news/`:
  `news-<repo>.unread`, `news-<repo>.read`, and `news-<repo>.skip`, each
  one item name per line, owned `root:portage`, mode 664.
- `portage.news` (public) provides parsing, validation, relevance, and
  unread counts; it provides no mark-read/unread API — that logic exists
  only in `/usr/share/eselect/modules/news.eselect` (list moves between the
  two files) and in the private `_emerge` package.
- The server runs as root (docs/deployment.md), which is what writing
  `root:portage` state files requires.
- Direct state-file writes without emerge have precedent in this codebase:
  `repos_conf.py` writes `repos.conf` atomically.

## Impact

- **Code**: new tools module `src/mcp_gentoo/news.py` registered from
  `server.py`, and a new typed-facade adapter `src/mcp_gentoo/portage_news.py`
  for item discovery, GLEP 42 parsing and relevance, and state-list
  mutation. `portage_news.py` becomes the fifth Portage importer sanctioned
  by `tests/unit/test_portage_boundary.py`, whose sanctioned set this change
  extends. The write-boundary choice — direct state-file mutation through
  Portage's own locking and write primitives, with no eselect or emerge
  subprocess — follows the ADR 0009/0010 precedent and gets its own ADR
  (0015); it does not deviate from ADR 0003, whose emerge-for-writes rule
  targets merge orchestration.
- **Conventions**: logging follows ADR 0002 (module logger, stderr only, no
  new configuration); no new dependencies (Portage is system-provided,
  packaging unchanged); no deployment or secrets changes (state paths are
  fixed by GLEP 42; the service user already has the needed privileges).
- **Tests**: the boundary audit in `tests/unit/test_portage_boundary.py`
  sanctions the new adapter; unit tests for the list/state logic independent
  of Gentoo and Portage; real-Portage coverage in `tests/integration/`;
  `tests/prompts/` coverage review per the tasks rule.