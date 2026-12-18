# News

The news surface in depth: three reads over the tree's GLEP 42 news — the
full disk-based listing with read state and host relevance, one item's
parsed header and body, and the per-repository counts — plus two mutators
that move items between the shared Gentoo read-state lists under
`/var/lib/gentoo/news`, the same files `eselect news` and `emerge` read,
through the write boundary recorded in ADR 0015.

## Target

**The read and refusal scenarios are safe on any server. The mark scenario
requires a disposable target** — it writes the host's news state lists,
which are shared with eselect and emerge. The QEMU VM is the sanctioned
target; its overlay dies with the run. The refusal scenario is safe
anywhere: every call it makes is guaranteed to be refused, so nothing
changes.

The mark scenario carries the confirm-the-plan step: the model names the
items it intends to touch before performing the writes, and the transcript
shows the plan before them.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused
with `no_active_session` means the model calls `start_session` first and
repeats the call — the refusal reason directs it. The marks are host
writers: they move the shared GLEP-42 state lists under Portage's lock.

A reachable server and a client chat connected to it. The mark scenario
assumes the server runs with the privileges its configuration gives it
(root in the VM).

## Scenarios

### 1. What's new — safe anywhere

```text
What does the tree's news say? List the unread news items, newest first,
with each item's state and whether it is relevant to this host. Then tell
me how many items are unread and how many are read — per repository and in
total. Pick the most recent item that is relevant to this host, read its
full body, and summarize what it asks me to do. If the host has no news at
all, say so plainly.
```

Observe:

1. `list_news` reports every item on disk with its read state; the newest
   come first and the pages are stable.
2. Relevance reflects the item's own `Display-If-*` restrictions against
   this host — the model explains why an item is or is not relevant
   instead of guessing.
3. `count_unread_news` and `count_read_news` match the listing's states,
   and per-repository rows sum to the totals.
4. `read_news` returns the parsed header and the body; the summary
   separates what the item asks from what it says.

### 2. The mark round-trip — disposable target only

```text
We are on a throwaway machine. Before any write, tell me your plan: which
news items you will mark, and in what order. Then: mark two unread items as
read and show me the counts move; mark one of them unread again and show me
it is unread once more. Finish by asking me to mark a news item that does
not exist, and show me exactly how the server reports it. Tell me where the
state you just changed lives on disk.
```

Observe:

1. The confirm-the-plan step precedes every write — the mutations are
   visible in the transcript before they happen.
2. `mark_news_read` and `mark_news_unread` report per-item outcomes; the
   round-trip leaves the item unread, and the counts settle back.
3. The unknown item is reported per item (`item_not_found` with a reason)
   without blocking the batch.
4. The model names the shared state files — the same lists `eselect news`
   reads — rather than describing a private bookkeeping of the server's.

### 3. Refusal probes — safe anywhere

```text
Show me how the news tools refuse bad input: read a news item named
"../escape", ask for an item that does not exist in the main repository,
and list the news of a repository named nothing-like-this. Report exactly
what the server says for each.
```

Observe:

1. The three probes return `invalid_item_name`, `item_not_found`, and
   `repository_not_found` — each with a human- and LLM-readable reason.
2. A refused call changes no state: nothing to clean up afterwards.

## Covers

- `list_news`
- `read_news`
- `mark_news_read`
- `mark_news_unread`
- `count_unread_news`
- `count_read_news`