# News

The six `*news*` tools answer the question the sync tools raise but never
answer themselves: **what does the tree's news say, and what have you
read?** Gentoo repositories carry GLEP 42 news under `metadata/news` —
upgrade instructions, migrations, security notes — refreshed by every sync.
These tools list every item on disk, read any item's full text, move items
between read and unread in the shared Gentoo state files, and count both.
The formal requirements live in the `news` capability spec; the shared
request/response conventions live in [Query
conventions](query-conventions.md).

The read state is not the server's private bookkeeping: it is the pair of
lists `eselect news` and `emerge` already use —
`/var/lib/gentoo/news/news-<repo>.read` and `news-<repo>.unread` — and the
mark tools write those same files through the typed adapter and the write
boundary recorded in [ADR 0015](adr/0015-news-write-boundary.md): direct
atomic edits under Portage's own locking, never an `eselect` or `emerge`
subprocess. Mark an item read here and `eselect news list` shows it read;
mark it unread there and these tools agree.

## Calling them

| Tool | Arguments | What it does |
|---|---|---|
| `list_news` | `repository`, `relevant_only`, `offset`, `limit` | Every news item on disk, newest first, with state and relevance. |
| `read_news` | `repository`, `item`, `language` | One item's parsed header and body. |
| `mark_news_read` | `repository`, `items` | Move items into the read-state list. |
| `mark_news_unread` | `repository`, `items` | Move items into the unread-state list. |
| `count_unread_news` | `repository` | Per-repository and total unread counts. |
| `count_read_news` | `repository` | Per-repository and total read counts. |

`repository` is a repository name; omitted or `null` where allowed, it means
every configured repository. `items` is a list of item names — directory
names under the repository's `metadata/news`, each a single path component.
All six tools read tree data, so all six refuse with `sync_in_progress`
while a repository synchronization runs (query-conventions).

## The visibility model: everything on disk

`list_news` lists every subdirectory of each repository's `metadata/news`
directory — the sync artifacts beside the items (`Manifest`, `README`,
timestamp files) are not items. An item is **read** when its name sits in
the repository's `news-<repo>.read` list and **unread** otherwise, including
when it appears in no state list at all: a freshly synced item is unread
without anyone having to scan it. Names in a state list whose item a later
sync removed are ignored — disk is the truth.

```json
{
  "status": "ok",
  "entries": [
    {
      "repository": "gentoo",
      "name": "2026-10-15-plasma68-retires-x11",
      "posted": "2026-10-15",
      "title": "KDE Plasma 6.8 retires X11 session",
      "read": false,
      "relevant": false,
      "reason": null
    }
  ],
  "total": 123,
  "offset": 0,
  "limit": 512,
  "reason": null
}
```

Entries come newest first (posted date, then name) and paginate with
`offset`/`limit` and the matching `total`. Arguments outside those domains
refuse with `invalid_page` and a reason (query-conventions) — no listing
runs. `posted` and `title` fall back to
the item name's date prefix and the item name when the header does not
parse; `reason` then explains what could not be read — an item that fails
GLEP 42 validation or ships no text file is listed with its reason, never
dropped.

### Relevance is reported, never enforced

`relevant` says whether the item's GLEP 42 display restrictions
(`Display-If-Installed`, `Display-If-Profile`, `Display-If-Keyword`) match
this host — the installed packages, the active profile, the architecture.
The same semantics `emerge` applies when it decides what to notify you
about. The flag is information: only `relevant_only: true` narrows the
listing, and an omitted filter yields every item (query-conventions). An
item that cannot be evaluated — no readable text, invalid, or a profile
restriction with no profile to check — is reported not relevant, with the
reason when it is the item's own fault.

## read_news — the item's text

`read_news(repository, item)` returns the parsed GLEP 42 header — `Title`,
`Author`, `Posted`, `Revision`, `News-Item-Format`, and any other header
line — and the body text. Reading never changes the read state: marking is
the mark tools' job.

The optional `language` selects the item's `<item>.<lang>.txt` file and
defaults to English; when the item does not ship the requested language the
English file is served and the switch reported in `fallback`. An item that
fails validation still reads: its text comes back with the validity problem
in `reason`. An item directory that ships no language file at all is a
successful empty read with the reason — the item exists, so this is not
`item_not_found`.

Statuses: `ok`, `invalid_item_name`, `invalid_language`, `item_not_found`,
`repository_not_found`.

## The mark tools — shared state, per-item outcomes

`mark_news_read` and `mark_news_unread` move each item's name between the
two state lists — one atomic write pair under the unread file's
`portage.locks` sidecar lock, the same lock `emerge`'s news scan takes, so
the tools serialize against each other and against `eselect`. Writes carry
GLEP 42 ownership: root-owned, portage-grouped, group-writable. The
repository's `.skip` bookkeeping file — `emerge`'s record of which items it
has already considered — is never touched, and neither tool ever calls
`emerge`'s scan: reads and marks are the only writers of the two lists.

Marking is **idempotent**: marking an already-read item read succeeds
without the lists changing. The call applies **partially**: an item that is
not on disk (or whose name breaks the grammar) is reported per item and
never blocks the others.

```json
{
  "status": "ok",
  "reason": null,
  "applied": ["2026-10-15-plasma68-retires-x11"],
  "rejected": [
    {
      "item": "2026-01-09-news-fixture-ghost",
      "rejection": "item_not_found",
      "reason": "the repository 'gentoo' carries no news item named '2026-01-09-news-fixture-ghost'"
    }
  ]
}
```

Statuses: `ok`, `repository_not_found`; per-item rejections carry
`invalid_item_name` or `item_not_found`.

## The count tools

`count_unread_news` and `count_read_news` report, per repository and in
total, how many on-disk items are unread or read. The counts are disk-based
and match the states `list_news` reports — per repository, the two sum to
the number of items on disk — and unparseable items count. A repository
without a `metadata/news` directory is omitted; a named repository that is
not configured is `repository_not_found`.

```json
{
  "status": "ok",
  "counts": [
    {"repository": "gentoo", "unread": 86},
    {"repository": "guru", "unread": 1}
  ],
  "total": 87,
  "reason": null
}
```

## A note on notifications

These tools report; they do not notify. `emerge`'s end-of-run
"IMPORTANT: N news items" flow is `emerge`'s own, gated by `FEATURES`, and
out of scope here — the count tools expose the numbers, and the client
decides what to do with them.