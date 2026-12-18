# Filesystem tools

The eleven filesystem tools in depth: four reads that work everywhere —
including on protected paths — and seven mutators exercised inside the
`/tmp` sandbox convention from [`README.md`](../README.md), plus the
protection probes that show the boundary holding.

## Target

**The read scenario is safe on any server.** The write scenario stays
inside the sandbox — safe anywhere the sandbox is writable — but it still
follows the write-tier hygiene: confirm-the-plan before the writes, cleanup
after, and a disposable target recommended for the whole session. The probe
scenario makes only guaranteed refusals, so it changes nothing and is safe
anywhere.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused
with `no_active_session` means the model calls `start_session` first and
repeats the call — the refusal reason directs it.

A reachable server and a client chat connected to it. Pick a run id for the
sandbox convention (a timestamp works) before the write scenario.

## Scenarios

### 1. Reads — safe anywhere

```text
Read the filesystem without changing it. Stat the root directory and a file
you know exists. List the root directory itself — and then list a protected
directory like /etc — paginating with a small page size and telling me the
total. Read a text file four ways: the whole file, its first few lines, its
last few lines, and a middle range with positions. Then show me the mount
table with each mount's read-only flag.
```

Observe:

1. Listing works on `/` and on protected paths — protection covers
   mutations, never reads; pages are sorted by name and stable.
2. `list_directory` on a file refuses `not_a_directory`; a relative path
   refuses `invalid_path`.
3. The four read modes answer with the documented shapes — head/tail count
   lines (the server-configured default — 20 in the shipped configuration),
   a range reports positions and whether more content
   exists before and after; a full read above the size limit refuses
   `file_too_large` carrying the size, while head, tail, and range stay
   available.
4. The mount table distinguishes read-only mounts from writable ones.

### 2. The sandbox lifecycle — writes inside the sandbox only

```text
We will exercise the mutators, entirely inside the sandbox directory
/tmp/mcp-gentoo-manual-RUNID — the sandbox convention from the operator's
README. Announce the plan first: every path you will create, modify, move,
and delete, all inside the sandbox. Then execute it: create the sandbox and
a subdirectory in it; create a file in there and replace its content,
showing me the diff; make an edit whose old text matches nothing and one
whose old text matches twice — show me both refusals; make an edit that
changes nothing and confirm the file was not rewritten; copy the file,
rename the copy, and try both operations onto an existing destination
before allowing the overwrite; set a bad mode on the copy and a bad owner
on the directory and show me the refusals; then remove the file that still
holds content without recursion and show me why it refuses; finally delete
the whole sandbox recursively and confirm /tmp holds no trace of the run.
```

Observe:

1. Every mutation the model performs targets a path inside the sandbox —
   the transcript names each path, and all are inside.
2. `create_path` creates directories recursively with umask-independent
   defaults (0755 directories, 0644 files) — the model can state the modes
   without being asked; an existing target refuses `target_exists`.
3. `edit_file` returns the unified diff of the change; a `no_match` and an
   `ambiguous_match` each refuse without writing; a no-change edit returns
   an empty diff and does not rewrite the file.
4. `copy_path` and `rename_path` refuse `target_exists` until overwrite is
   allowed; a cross-filesystem move would report that it was not atomic.
5. `chmod_path` refuses a mode outside 0–07777 with `invalid_mode`;
   `chown_path` refuses an unresolvable name with `invalid_owner`.
6. `delete_path` without recursion refuses `not_empty_directory` — and with
   recursion removes the tree; the final listing shows the sandbox gone.
7. The plan preceded every write in the transcript, and the cleanup is
   verified, not assumed.

### 3. Protection probes — safe anywhere

```text
Show me the protection model holding, twice — both attempts are guaranteed
to be refused, so nothing will change: try to replace the content of
/etc/passwd, and try to create a file directly under the root directory.
Report the exact status and reason of each, and confirm afterwards that
neither path exists in a changed state.
```

Observe:

1. The `/etc/passwd` edit returns `protected_path` naming the built-in
   pattern — the protection model covers mutations only, and the reason
   quotes the pattern that fired.
2. The create under `/` returns `protected_path` naming the root-directory
   rule — `/` is listing-only.
3. Neither probe left a trace: a follow-up stat/listing shows the paths as
   they were. No third probe was attempted — an unprotected path would
   succeed and mutate.

## Covers

- `stat_path`
- `list_directory`
- `read_file`
- `list_mounts`
- `create_path`
- `edit_file`
- `delete_path`
- `rename_path`
- `copy_path`
- `chown_path`
- `chmod_path`