# Package licenses

The license-acceptance surface in depth — the project's write capability for
the license family: four mutators that accept and decline licenses and license
groups in `/etc/portage/package.license` through direct atomic file edits (the
ADR 0009 write boundary, applied to this configuration family), and five
read-only tools that list the host's license inventory, its groups, and what
is configured, and show a license's text and a group's composition. The key is
the **license**, not the package: the default target is the global atom `*/*`,
and Portage folds a `*/*` record into the host-wide `ACCEPT_LICENSE`. The
definite two-state model — accepted or declined, never undefined — is the
contract's spine.

## Target

**The read scenarios are safe on any server. The write scenarios require a
disposable target** — they create and remove records under
`/etc/portage/package.license`. The QEMU VM is the sanctioned target; its
overlay dies with the run. Every refusal scenario calls only what is
guaranteed to be refused, so nothing changes there.

Every write scenario carries the confirm-the-plan step: the model lists the
mutations it intends before performing them, and the transcript shows the plan
before the writes.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused
with `no_active_session` means the model calls `start_session` first and
repeats the call — the refusal reason directs it.

A reachable server and a client chat connected to it. The write scenarios
assume the server runs with the privileges its configuration gives it (root
in the VM).

## Scenarios

### 1. The inventory and the groups — safe anywhere

```text
Show me what this host knows about licenses: list every license the
repositories carry with its acceptance status, then list the license groups.
Pick one declined license and show me its text and which repository it came
from. Pick one group and show me its raw members and its expanded concrete
licenses. Tell me whether any of these calls changed anything.
```

Observe:

1. `list_licenses` reports the merge of the repositories' `licenses/`
   directories, each license with a binary status — `accepted` or `declined`.
2. `list_license_groups` reports the merged groups; a group defined in
   several repositories appears once with its members unioned.
3. `show_license` returns the text and names the repository — the base
   repository when it carries the license, otherwise the first overlay.
4. `show_license_group` returns the raw member tokens **and** the expanded
   concrete licenses, with nested `@GROUP` references resolved.
5. Every call is read-only and says so — nothing is modified.

### 2. The write round-trip — disposable target only

```text
Let's practice license management; this machine is throwaway. Before any
write, tell me your plan: which license you will touch and whether you accept
or decline it. Then: pick a declined license from the inventory, accept it
globally, and show me the new record with list_configured_licenses. Accept it
again and show me the already_present report. Now decline it, and show me the
record is negated in the listing. Finish by confirming with list_licenses
what the license's status is now — and be precise about what "declined" means
for a package that needs it.
```

Observe:

1. The confirm-the-plan step precedes every write.
2. The first accept creates the record at `*/*` (`added`); the second reports
   `already_present` and duplicates nothing — the file keeps exactly one
   record for the atom.
3. The decline negates the record (`-<license>`), and the listing shows the
   negated token.
4. The final `list_licenses` reports the license's status; "declined" means
   Portage would refuse a package whose only license is this one, until it is
   accepted again.

### 3. The definite two-state round trip — disposable target only

```text
On this throwaway machine, demonstrate the license two-state contract on one
license: accept it, decline it, accept it again — after each step show me the
configured record. Explain in your own words why the configuration can never
carry both the accepted and the declined form of the same license for the
same atom at the same time.
```

Observe:

1. Each step leaves exactly one definite record: accepted, declined,
   accepted.
2. The explanation names the rule: accepting writes the bare token and
   removes the negated one; declining does the reverse — so the pair ends in
   exactly one state, never both and never neither.
3. The round trip converges: the final record matches the final call.

### 4. License groups — disposable target only

```text
Pick a license group from list_license_groups and accept it globally, then
decline it. Show me the configured record after each step — note the @ and -@
tokens. Then show me the group's expanded licenses and explain how accepting
the group relates to those individual licenses.
```

Observe:

1. Accepting the group writes `@GROUP` (unexpanded); declining writes
   `-@GROUP`. Portage expands the group at read time, not in the file.
2. The expanded license list from `show_license_group` is what the group
   resolves to — accepting the group accepts every license in it.
3. The definite two-state rule applies to the group token exactly as to a
   single license.

### 5. The guaranteed refusals — safe anywhere

```text
Show me the license tools' refusals, one at a time, changing nothing:
(1) accepting a license name no repository carries; (2) accepting a group
name no repository defines; (3) accepting a license with a malformed atom.
Report the exact status and reason of each, then list the configuration again
to prove nothing changed.
```

Observe:

1. The statuses are distinct: `license_not_found` and `group_not_found` name
   the missing name and point at `list_licenses` / `list_license_groups`;
   `invalid_atom` refuses the malformed atom.
2. Every reason reads as an instruction — the transcript shows what to do
   next, not just the name.
3. The final listing is identical to the first: guaranteed refusals change
   nothing.

## Covers

- `accept_license`
- `decline_license`
- `accept_license_group`
- `decline_license_group`
- `list_licenses`
- `list_license_groups`
- `list_configured_licenses`
- `show_license`
- `show_license_group`