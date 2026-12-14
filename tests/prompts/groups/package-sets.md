# Package sets

The package-set surface in depth — the project's first write capability:
two reads, four mutators that edit files under `/etc/portage/sets` through
the write boundary (ADR 0009), and the system-set rule that makes system
sets read-only.

## Target

**The read scenario is safe on any server. The write scenarios require a
disposable target** — they create, modify, and delete files under
`/etc/portage/sets`. The QEMU VM is the sanctioned target; its overlay dies
with the run. The refusal scenario is safe anywhere: every call it makes is
guaranteed to be refused, so nothing changes.

Every write scenario carries the confirm-the-plan step: the model lists the
mutations it intends before performing them, and the transcript shows the
plan before the writes.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused
with `no_active_session` means the model calls `start_session` first and
repeats the call — the refusal reason directs it.

A reachable server and a client chat connected to it. The write scenarios
assume the server runs with the privileges its configuration gives it (root
in the VM).

## Scenarios

### 1. Reads — safe anywhere

```text
Show me the package sets on this host: every set and whether it is a system
set or a user set. Then show me the resolved members of the "world" set —
references expanded, not raw lines — with its total. Finally, ask for a set
that does not exist and show me the refusal.
```

Observe:

1. `list_sets` separates `system` from `user` kinds, sorted by name.
2. `get_set` resolves references — a set defined by references reports its
   true members; the total counts every member and the pages are stable.
3. An unknown set returns `set_not_found` with a reason, and `kind` is
   null — not an empty success.

### 2. The write round-trip — disposable target only

```text
We are on a throwaway machine. Before any write, tell me your plan: which
set you will create, which atoms you will add and remove, and in what order.
Then execute it: create a user set named mcp-manual-test; add two packages
from the tree to it — and in the same call also one atom Portage rejects and
one package the set already carries after the first add; show me the set's
members; remove one of the added packages — and also ask to remove one that
is not in the set; then delete the whole set and confirm it is gone from the
set list.
```

Observe:

1. The plan precedes the writes in the transcript — every mutation is
   visible before it happens.
2. `add_to_set` applies partially: the valid atoms land in one atomic
   write, and each unapplied atom comes back `rejected` with its reason —
   `invalid_atom` or `already_in_set` — never silently dropped.
3. `remove_from_set` is symmetric: applied plus `not_in_set` rejections.
4. `delete_set` removes the file; the final `list_sets` shows no trace —
   the cleanup is verified, not assumed.

### 3. The refusals — safe anywhere

```text
Show me how the server protects the system. Announce which write calls you
plan to make, then make exactly these — every one is guaranteed to be
refused, so nothing will change: add a package to the "world" set; delete
the "world" set; create a set named "world"; create a set whose name breaks
the rules, like one starting with "@" or containing a path separator.
Report the exact status of each call.
```

Observe:

1. Mutating a system set — add or delete — returns `system_set`: system
   sets are read-only, and the refusal names the set.
2. Creating a set that collides with a system set returns `set_exists` —
   a created set never shadows a system set.
3. A name breaking the rules returns `invalid_set_name` with the rule it
   broke — path components, `@` prefix, `.` prefix, `~`/`.metadata` suffix.
4. Nothing on the host changed: a follow-up `list_sets` is identical to the
   first read.

## Covers

- `list_sets`
- `get_set`
- `create_set`
- `delete_set`
- `add_to_set`
- `remove_from_set`