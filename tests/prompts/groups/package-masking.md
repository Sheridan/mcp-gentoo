# Package masking

The masking-configuration surface in depth — the project's third write
capability: a symmetric pair of mutators that edit
`/etc/portage/package.mask` and `/etc/portage/package.unmask` through
direct atomic file edits (the ADR 0009 write boundary, applied to this
configuration family), one read-only listing over both, and the wildcard
policy that refuses category-wide records as input and gates on existing
ones. The per-version masking picture lives in package inspection — that
group file covers `inspect_package`'s `masked`/`masking_reasons` fields.

The loader reads both files line by line as bare atoms, so a mask record
carries its reason as a trailing comment (`cat/pkg # reason`) — the only
form Portage sees. A line with free text after the atom is invisible to
the tools and left untouched for the operator. The wildcard gates and the
single-file migration are covered by the automated suite; the tools refuse
wildcard input, so seeding a manual gate demo is deliberately an operator
act.

## Target

**The read and refusal scenarios are safe on any server. The write
scenarios require a disposable target** — they create and remove records
under `/etc/portage/package.mask` and `/etc/portage/package.unmask`, and
they change what `emerge` refuses to build on the target. The QEMU VM is
the sanctioned target; its overlay dies with the run. Every refusal
scenario calls only what is guaranteed to be refused, so nothing changes
there.

Every write scenario carries the confirm-the-plan step: the model lists
the mutations it intends before performing them, and the transcript shows
the plan before the writes.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused
with `no_active_session` means the model calls `start_session` first and
repeats the call — the refusal reason directs it.

A reachable server and a client chat connected to it. The write scenarios
assume the server runs with the privileges its configuration gives it
(root in the VM).

## Scenarios

### 1. The overview — safe anywhere

```text
Show me the masking configuration on this host: list every record in
package.mask with its reason, and every entry in package.unmask. Then
narrow the listing to one category. Tell me whether any of these calls
changed anything, and cross-check one package the listing shows with
inspect_package: does its masked flag and masking_reasons agree with what
the listing shows?
```

Observe:

1. `list_configured_masks` reports both families — mask entries with the
   atom as written plus its reason (empty when the record is bare),
   unmask entries with their atoms, in a stable scan order.
2. The category filter narrows; the listing is read-only and says so —
   the configuration is untouched.
3. The cross-check agrees: `inspect_package`'s `masked` is true exactly
   when `masking_reasons` is non-empty, and a `package.mask` reason maps
   to the configuration the listing shows.

### 2. The write round-trip — disposable target only

```text
Let's practice masking management; this machine is throwaway. Before any
write, tell me your plan: which package you will touch and which action.
Then: pick a real package from the tree that is not masked yet, mask it
with a reason you state, and show me the record in the listing — the
reason travels as a trailing comment. Confirm with inspect_package that
the version's masking_reasons mention package.mask. Mask it again and
show me the already_masked report with the original reason kept. Now
unmask it, show me the listing swapped sides — the mask record gone, the
override entry present — and confirm the inspection's package.mask reason
disappeared. Finally, mask it again with a different reason: show me the
tool removed your unmask entry as cleanup, and that the new reason stands.
```

Observe:

1. The confirm-the-plan step precedes every write.
2. The first mask creates the record in the category file (`added`), the
   reason preserved as a comment; the inspection reports `package.mask`.
3. The second mask reports `already_masked` — a mask call never changes a
   recorded reason; replacing one is the unmask-then-mask round trip this
   scenario performs.
4. The unmask removes the mask record (`removed_mask`, with file and
   line) and records the override entry; the inspection's `package.mask`
   reason is gone.
5. The re-mask removes the unmask entry (`removed_unmask`) — the cleanup
   that keeps a recorded mask from being silently cancelled — and the new
   reason stands. The pair is the complete surface: a package the tools
   touched always carries one family's record; there is no
   "remove the user record entirely" call, by design.

### 3. The guaranteed refusals — safe anywhere

```text
Show me the masking tools' refusals, one at a time, changing nothing:
(1) an empty packages list; (2) an empty reason for mask_package; (3) the
negative atom "-dev-libs/openssl"; (4) the category wildcard
"dev-libs/*" as a package; (5) the bare CPV "dev-libs/openssl-3.0.0" —
no "=" — as a package. Report the exact status and reason of each, then
list the configuration again to prove nothing changed.
```

Observe:

1. The statuses are distinct: `empty_parameter` names the parameter,
   `negative_atom_unsupported` names the supported tools,
   `category_wildcard_unsupported` directs per-package calls, `invalid_atom`
   refuses the bare CPV (the loader grammar needs `=`).
2. Every reason reads as an instruction — the transcript shows what to do
   next, not just the token.
3. The final listing is identical to the first: guaranteed refusals change
   nothing.

## Covers

- `mask_package`
- `unmask_package`
- `list_configured_masks`