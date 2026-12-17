# Package history

The host's package-event timeline: `package_install_history` reports when
packages were installed and updated — every completed merge, plus every
attempt the log never saw through, marked `failed` — and
`package_uninstall_history` reports when packages were removed, with the
log's explicit unmerge failures marked `failed`. Both read the emerge log
(the vdb carries the current state only, and Portage keeps no history API),
paginate newest-first, take an optional package atom, and bound the timeline
to a time window — absolute `since`/`until` bounds, or a relative `last`
resolved at the moment of the call. The formal requirements live in the
`package-history` capability spec; the shared conventions live in the
query-conventions tour.

## Target

Both tools are reads and safe on any server — but the timeline is only
interesting where emerge history exists. The richest transcript comes after
the `package-installation` group file's scenarios: the VM then carries
fresh merges, a replacement unmerge, and — if a build was failed
deliberately — a `failed` entry. On a quiet host, `ok` with zero entries
is the honest answer for a package the log never saw, and it is an
observation too (scenario 4). The missing-log refusal (`log_unavailable`)
is integration-suite territory: a tour host always carries a live log.

## Prerequisites

A reachable server and a client chat. No session is needed: the tools
mutate nothing, and the journal records nothing. The host's emerge log is
read as-is — the current file only.

## Scenarios

### 1. The timeline of recent activity

```text
Report what was installed or updated on this host most recently: pull the
newest page of the install history and summarize it — the packages, their
versions, and the times, newest first. Report the total the response
carries, then page once more with an offset and confirm the pages line up
with the total.
```

Observe:

1. `source` names the log the call read — the emerge log resolved from the
   host's Portage configuration, never a guessed path.
2. `total` counts every matching entry, successes and failures alike; the
   pages are slices of that one ordered list, newest first.
3. Each entry is a time and a CPV — the tool reports facts, and the model
   narrates them.

### 2. A window on time

```text
Ask for the install history of the last 7 days — call the tool with `last`
set to `7d` — and summarize what comes back. Report the `window` the
response echoes, both bounds and what they mean for this call.
```

Observe:

1. The `last` window resolves at call time: the echoed `window.since` is
   the actual cut — the moment of the call minus seven days — not the
   literal string, so "now" becomes visible fact.
2. `window.until` is `null`: a relative window is bounded below only,
   ending now. `total` counts the in-window entries — the window applies
   before pagination.
3. The same window works as an absolute pair: `since`/`until` bound the
   timeline between two ISO-8601 timestamps, inclusive on both ends.

### 3. One package, failures marked

```text
Pick a package this host has history for — the install loop's package if
it merged more than once, otherwise any package the timeline lists — and
report its full install timeline: every merge, and every attempt that
never completed. Explain what a failed entry means here, and what it does
not mean.
```

Observe:

1. The atom filter narrows the timeline to that package's CPVs — a history
   entry reports even for packages no tree carries.
2. A failed entry states the fact — the log recorded no completion — and
   the model explains that a failed build and an interrupted run look
   alike in the log, and the tool does not guess the cause.
3. Retries across time resolve: a killed start stays failed while the
   later completion closes the retry.

### 4. The removal timeline

```text
Report the removal history of the same package: when it was unmerged, and
which of those removals were replacements during an update. Then ask for
the removal history of a package in valid atom form that the log has
never seen — report the answer verbatim.
```

Observe:

1. Successful unmerges are entries; the log's explicit unmerge failures
   carry `failed` — exact, no inference. An unmerge start with neither
   marker is not reported.
2. Replacement unmerges — the old version removed during an update — are
   removal facts too, and the model says so.
3. The unseen package answers `ok` with zero entries: no history and no
   log are different answers, and the empty one is honest.

### 5. The refusals

```text
Try the atom `*` and the glob `dev-libs/*` on both history tools, and a
window the grammar does not allow — `last` set to `7 fortnights` — and
report every refusal verbatim. Then confirm nothing changed on the host:
no session was opened, the journal carries nothing new, and the log file
is the same size as before the calls.
```

Observe:

1. Both tools refuse `invalid_atom` with the shared reason wording — the
   grammar is the query-conventions one, and `*` is not in it.
2. A `last` outside the grammar is refused `invalid_time` with a reason
   naming the accepted form — a positive integer with an `s`/`m`/`h`/`d`
   suffix — so the mistake is learnable, not a dead end.
3. The refusals cost nothing: reads need no session, and the transcript
   proves the host is untouched.

## Covers

- `package_install_history`
- `package_uninstall_history`