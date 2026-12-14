# Profiles

The profile surface in depth: `list_profiles` reports every settable target
of every configured repository with the selection marked, `describe_profile`
reports one profile's declared facts, resolved hierarchy, and `make.defaults`
variables as written, and `set_profile` switches the selection by running
`eselect profile set` — the switch boundary recorded in
[ADR 0020](../../../docs/adr/0020-profile-management-boundaries.md). The
read side shells out to nothing: it parses the repositories'
`profiles/profiles.desc` files with eselect's own grammar and resolves the
hierarchies through Portage itself, so listing and description work on any
server.

## Target

**The listing and the description are safe on any server.** The switching
scenario requires a **disposable target** — it changes the host's selected
profile, which decides the USE defaults and the mask base of every later
build. The QEMU VM is the sanctioned target; its overlay dies with the run.
The confirm-the-plan step names the target and the repository before the
write.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused
with `no_active_session` means the model calls `start_session` first and
repeats the call — the refusal reason directs it.

A reachable server and a client chat connected to it. The switching scenario
assumes the server runs with the privileges its configuration gives it (root
in the VM), and a host with at least one declared target besides the current
selection.

## Scenarios

### 1. What profiles can this host switch to — safe anywhere

```text
Show me the Portage profiles on this machine. List every settable target of
every configured repository, with its recorded status and which one is
selected. Tell me which repository declares the selection, and flag any
target whose status is experimental.
```

Observe:

1. `list_profiles` reports each target with its repository attribution —
   overlay repositories included when they declare a `profiles.desc`, and
   repositories without one contributing nothing.
2. The selected entry is marked and the `active` report agrees with it —
   including when the selection is not a listed target.
3. The listing is a pure read: the transcript shows no state changed.

### 2. What a profile configures — safe anywhere

```text
Describe the selected profile: its declared status, EAPI, resolved parent
hierarchy with each member's repository, the make.defaults variables of
every hierarchy member, and its mask files. Then describe one more target
from the listing and say what differs between the two.
```

Observe:

1. The hierarchy resolves through parent references — cross-repository
   `repo:profile` forms included — and names every member's repository.
2. The `make.defaults` variables appear as written: `${...}` references
   intact, never expanded or emptied.
3. A broken parent chain or an unparseable file degrades its section with a
   reason while the rest of the report stands.

### 3. The switch round-trip — disposable target only

```text
We are on a throwaway machine. Before any write, tell me your plan: which
profile and repository you will switch to, and why. Then switch to a
declared target other than the current one, show me the selection move,
switch back, and show me it is settled.
```

Observe:

1. The confirm-the-plan step precedes the write — the mutation is visible in
   the transcript before it happens.
2. `set_profile` returns `switched` with the re-read selection, and a
   subsequent `list_profiles` marks the new target.
3. The round-trip leaves the host on its original profile; the model names
   where the selection lives (`/etc/portage/make.profile`) rather than a
   private bookkeeping.

### 4. Refusal probes — safe anywhere

```text
Show me how the profile tools refuse bad input: switch to a profile named
cobol, switch to a repository named cobol, and describe a profile named
cobol. Report exactly what the server says for each, and confirm nothing
changed.
```

Observe:

1. The unknown profile returns `profile_not_found` and the unknown
   repository `repository_not_found` — each with a human- and LLM-readable
   reason.
2. A refused call changes no state: nothing to clean up afterwards.

## Covers

- `list_profiles`
- `describe_profile`
- `set_profile`