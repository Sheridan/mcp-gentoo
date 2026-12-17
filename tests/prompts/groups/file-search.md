# File search

The two background-search tools in depth: launching a search, polling its
phase and progress, paginating matches, and the lifecycle refusals.
Read-only module — safe on any server.

## Target

Any running server. Searches run in the server's memory and die with it —
nothing to clean up, nothing to break.

## Prerequisites

A reachable server and a client chat connected to it, and a root directory
small enough that a search over it finishes quickly (`/etc/portage` works
when it exists).

## Scenarios

### 1. Name search, start to finish

```text
Launch a background search for file names matching "conf" under a root that
exists on this host and is small. While it runs, poll its status and tell me
the phase, how many paths it has scanned so far, how many matches it has
found so far, and the observation moment the response carries. When it
finishes, show me a page of the matches with their
paths, and the total. If any file could not be searched, show me the reason
it reports.
```

Observe:

1. The launch returns an id immediately and the server keeps serving — the
   search runs on its own thread.
2. `search_status` reports the `running` phase with scanned-path and
   match counts, then `completed`; matches paginate with `total_matches`.
   Every response carries `observed_at` — the server's clock at the
   response moment; the job's `started_at` and `finished_at` render as
   host-local ISO-8601 with offset, `finished_at` null while the job runs.
3. Per-file problems are listed with a reason — a search never hides what
   it could not read (query-conventions).
4. The name pattern is a case-sensitive, unanchored regex matched against
   full paths; the model can state the semantics.

### 2. Content search, and both at once

```text
Launch a second search that matches file content — a line-level pattern that
should hit something under the same root, like a common directive or comment
marker. Then launch a third that requires both a name pattern and a content
pattern, and confirm that a match must satisfy both. Poll all three to
completion and compare their totals.
```

Observe:

1. With only a content pattern, no names are matched and only lines are
   read; matches carry the paths and the matching lines.
2. With both patterns, both must match for an entry — the model can point
   at an entry that satisfies both and explain why.
3. Several searches run concurrently, each under its own id; none of the
   three disturbed the others.

### 3. The refusals and the memory lifecycle

```text
Show me the refusals: launch a search with a root that is not an absolute
path, one with an empty root list, and one with a broken regular expression
— an unclosed bracket. Then ask the status of a search id that was never
issued. For each, report the exact status.
```

Observe:

1. A non-absolute or empty root list refuses `invalid_path`; a broken
   pattern refuses `invalid_pattern` with a reason — the launch fails
   cleanly and no job is created.
2. An unknown search id reports `not_found` — jobs live in the server's
   memory and die with it; the refusal says so rather than hanging, and
   still carries `observed_at` with null job timestamps — the observation
   moment is real even when the job is not.
3. A search already running is never aborted by any of these — the model
   can confirm the earlier searches still report their phases.

## Covers

- `search_files`
- `search_status`