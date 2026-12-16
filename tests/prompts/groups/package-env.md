# Package environment

The per-package environment-override surface — the `package-env` family.
`/etc/portage/package.env` maps package atoms to env files, and
`/etc/portage/env/<name>` holds each env file: a make.conf fragment applied when
the matching package builds. Four tools cover it — two read-only
(`list_configured_envs`, `inspect_env`) and two mutators (`add_package_env`,
`remove_package_env`, the ADR 0028 write boundary). The per-version picture —
which envs apply to a version — is covered by the package-inspection group file;
the env file *content* is a make.conf fragment the filesystem tools own.

The loader merges a same-atom record across the files that name it and folds
`*/*` into the global configuration (trap 62 in [Portage API
traps](../../../docs/portage-api-traps.md)), so the listing reports what the
configuration really carries: a record naming a missing env file is **dangling**,
an env file no record references is **orphan**. The write tools refuse
category and global wildcards as input, create a missing env file empty (and say
so), and delete an env file a removal orphans — scoped to this call, guarded,
and reported.

## Target

**The read scenarios are safe on any server. The write scenarios require a
disposable target** — they create and remove records under
`/etc/portage/package.env` and create and delete env files under
`/etc/portage/env`, changing what `emerge` applies when the matching packages
build. The QEMU VM is the sanctioned target; its overlay dies with the run. Every
refusal scenario calls only what is guaranteed to be refused, so nothing changes
there.

Every write scenario carries the confirm-the-plan step: the model lists the
mutations it intends before performing them, and the transcript shows the plan
before the writes.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused with
`no_active_session` means the model calls `start_session` first and repeats the
call — the refusal reason directs it.

A reachable server and a client chat connected to it.

## Scenarios

### 1. The read overview — safe anywhere

```text
Show me the per-package environment configuration on this host: list every
env file under /etc/portage/env and every record in package.env with its
atom, its env names, and its file-and-line provenance. Point out any record
that names a missing env file and any env file no record references. Then
narrow the listing to one category, pick one env the listing shows and
inspect it — which atoms does it apply to, and what else does each of those
atoms carry? Finish by inspecting an env name that does not exist and show me
exactly how that is reported.
```

Observe:

1. `list_configured_envs` reports both sides — env files with their paths and
   referencing atoms, records with their atoms, env names, and provenance —
   and the dangling and orphan flags are surfaced, not hidden.
2. The category filter narrows the records; a wildcard record the host carries
   is listed like any other; the env-file side is reported in full.
3. `inspect_env` reports the env file and every atom referencing it, each with
   its full env list; an unknown env name is a successful `not_found`, never
   an error.
4. No state-changing call appears in the transcript — the configuration is
   untouched.

### 2. The write round-trip — disposable target only

```text
Let's practice per-package env management; this machine is throwaway. Before
any write, tell me your plan: which package you will touch and which env(s).
Then: pick a real package from the tree, assign it an env you name (the env
file may not exist yet — show me the tool creates it empty and tells you to
configure it), show me the record in the listing, assign a second env to the
same package and show me both listed in order, then remove the first env and
show me the record narrowed — and the env file it no longer references is gone.
Finally assign the last env's removal too, show me the record disappear, and
try to assign a whole category (dev-libs/*) and show me the refusal.
```

Observe:

1. The confirm-the-plan step precedes every write.
2. The first assign creates the record and — for a missing env — the empty file,
   reported as created and needing configuration; the listing shows it.
3. The second assign appends after the first (the application order); the
   already-present env is not duplicated.
4. The removal narrows the record and deletes the env file it orphaned — and
   only that file: one still referenced by another package survives.
5. The category wildcard is refused `category_wildcard_unsupported` — a
   guaranteed refusal that changes nothing.

## Covers

- `list_configured_envs`
- `inspect_env`
- `add_package_env`
- `remove_package_env`