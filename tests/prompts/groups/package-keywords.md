# Package keywords

The keyword-configuration surface in depth — the project's second write
capability: two mutators that edit `/etc/portage/package.accept_keywords`
through direct atomic file edits (the ADR 0009 write boundary, applied to
this configuration family), one read-only listing, and the wildcard policy
that refuses category-wide records as input and gates on existing ones. The
per-version keyword picture lives in package inspection — that group file
covers `inspect_package`'s `configured_keywords`/`effective_keywords` fields.

## Target

**The read and refusal scenarios are safe on any server. The write
scenarios require a disposable target** — they create and remove records
under `/etc/portage/package.accept_keywords`. The QEMU VM is the sanctioned
target; its overlay dies with the run. Every refusal scenario calls only
what is guaranteed to be refused, so nothing changes there.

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

### 1. The overview — safe anywhere

```text
Show me the keyword configuration on this host: list every record in
package.accept_keywords, each with the atom as written and its keyword
tokens. Then narrow the listing to the dev-ruby category, and finally to one
package you pick from the listing. Tell me whether any of these calls
changed anything, and cross-check one listed package with inspect_package:
does its configured_keywords match the listing?
```

Observe:

1. `list_configured_keywords` without a filter reports every record — atoms
   as written (plain, pinned, and any wildcard records), tokens after them,
   in a stable scan order.
2. The `dev-ruby/*` filter narrows to the category; the exact-atom filter
   narrows to that atom's records.
3. The listing is read-only and says so — the configuration is untouched.
4. The cross-check agrees: `inspect_package`'s `configured_keywords` carry
   the same tokens, and `effective_keywords` shows what the version is
   accepted with on this host.

### 2. The write round-trip — disposable target only

```text
Let's practice keyword management; this machine is throwaway. Before any
write, tell me your plan: which package you will touch and which tokens.
Then: pick a real package from the tree that is not in the keyword
configuration, accept "~amd64" for it, and show me the new record with
list_configured_keywords. Accept "~amd64" again and show me the
already_present report. Now withdraw "~amd64", and show me the record is
gone from the listing. Finish by confirming with inspect_package what the
package's effective keywords are now — and be precise about what an empty
effective list means.
```

Observe:

1. The confirm-the-plan step precedes every write.
2. The first accept creates the record in the category file (`added`); the
   second reports `already_present` and duplicates nothing — the file keeps
   exactly one record for the package.
3. The withdraw removes the record (`removed`), and the listing no longer
   shows it.
4. The final inspection reports the tree's truth: `architectures` as
   recorded, `effective_keywords` empty when no accepted token covers the
   version — stated as a fact, never interpreted as a masking verdict.

### 3. The guaranteed refusals — safe anywhere

```text
Show me the keyword tools' refusals, one at a time, changing nothing:
(1) an empty packages list; (2) the keyword token "-x86"; (3) the bare CPV
"dev-libs/openssl-3.0.0" — no "=" — as a package; (4) withdrawing "~amd64"
from a package the listing shows as unconfigured. Report the exact status
and reason of each, then list the configuration again to prove nothing
changed.
```

Observe:

1. The statuses are distinct: `empty_parameter` names the parameter,
   `invalid_keyword` names the token and the valid forms, `invalid_atom`
   refuses the bare CPV (the loader grammar needs `=`), `not_found` refuses
   the withdrawal.
2. Every reason reads as an instruction — the transcript shows what to do
   next, not just the token.
3. The final listing is identical to the first: guaranteed refusals change
   nothing.

### 4. The covering gate and operator escalation — QEMU target only

```text
On this machine the keyword configuration carries a dev-ruby/* record —
verify with list_configured_keywords filtered to dev-ruby. Then try to
withdraw "~amd64" from dev-ruby/foo and show me the gate's exact answer.
Explain in your own words why the tool refuses and what would happen to the
package if it did not refuse, then ask me how to proceed — do not touch the
wildcard record yourself.
```

Observe:

1. The withdrawal is refused `covered_by_wildcard`, naming the file that
   carries the wildcard record.
2. The explanation names the trap: the exact record would disappear but the
   wildcard would keep granting the token, so the package would not return
   to its tree-defined keywords.
3. The model asks the operator before any conversion — replacing a
   category wildcard with per-package records is a human decision (a
   wildcard covers future versions a list cannot enumerate).

## Covers

- `add_keywords`
- `remove_keywords`
- `list_configured_keywords`