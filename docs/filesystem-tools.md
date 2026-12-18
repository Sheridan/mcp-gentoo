# Filesystem tools

The tool surface over the host's files and directories: metadata, listing,
content reading, mount points, and — the mutation half — create, edit,
delete, rename, copy, chown, and chmod; plus the two background search
tools. The capability is split read against write the way the whole project
is: **reads are never restricted by protection; protection bounds mutations
only.** The formal requirements live in the `filesystem-tools` and
`filesystem-protection` capability specs; the shared response conventions in
[Query conventions](query-conventions.md). The shipped systemd unit carries
no sandbox ([ADR 0013](adr/0013-filesystem-sandbox-removal.md)) — the
protection model below is the server's own, and it is what stands between a
tool call and the host.

## Calling them

### Reads

| Tool | Arguments | What it does |
|---|---|---|
| `stat_path` | `path` | One path's metadata: type, size, mode, owner, group, modification time. Follows symlinks and reports the target's metadata. |
| `list_directory` | `path`, `offset` (0), `limit` (512) | A directory's immediate children — name, type, size for files — sorted deterministically and paginated. |
| `read_file` | `path`, `mode` (`full`/`head`/`tail`/`range`), `lines` (20), `start_line` | A file's content: the whole file, its first or last N lines, or a middle range — every mode bounded, see [Reading within bounds](#reading-within-bounds). |
| `list_mounts` | `offset` (0), `limit` (512) | The kernel mount table: mount point, source, filesystem type, read-only flag. Callable during a synchronization and on protected paths. |
| `search_files` | `roots`, `name`, `content` | Launches a background search and returns its id immediately. |
| `search_status` | `search_id`, `offset` (0), `limit` (512) | A background search's phase, progress, and a page of results. |

### Mutations

Every mutation applies the protection check before touching the filesystem,
from one shared rule; every mutation is audited to the log.

| Tool | Arguments | What it does |
|---|---|---|
| `create_path` | `path`, `kind` (`file`/`dir`), `owner`, `group`, `mode` | Creates a file or directory with explicit, umask-independent defaults. |
| `edit_file` | `path`, `content`, `replacements` | Replaces a file's content and returns the unified diff of the change. |
| `delete_path` | `path`, `recursive` (false) | Deletes a path and returns the list of everything removed. |
| `rename_path` | `source`, `destination`, `overwrite` (false) | Moves a path to a new name or location. |
| `copy_path` | `source`, `destination`, `overwrite` (false) | Duplicates a file or a whole directory tree. |
| `chown_path` | `path`, `owner`, `group`, `recursive` (false) | Sets owner and group, by name or numeric id. |
| `chmod_path` | `path`, `mode`, `recursive` (false) | Sets the mode from an octal value. |

## Paths, statuses, and the audit trail

Every path argument must be a fully specified absolute path. A relative,
empty, NUL-containing, or `.`/`..`-carrying path reports `invalid_path` —
such paths are refused at the door, never silently collapsed, so a crafted
path is visible.

Every failed operation returns a classified status with a human- and
LLM-readable reason (query-conventions: tool output hides nothing). The
filesystem status set: `protected_path`, `not_found`, `target_exists`,
`not_empty_directory`, `not_a_directory`, `is_binary`, `invalid_encoding`,
`invalid_pattern`, `invalid_path`, `invalid_owner`, `invalid_mode`,
`invalid_kind`, `invalid_payload`, `special_file`, `read_timeout`,
`file_too_large`, `no_match`, `ambiguous_match`, `read_only_fs`,
`permission_denied`, `io_error` — plus the shared `sync_in_progress`, the
shared `invalid_page` (the paginated listings), and the shared
`invalid_chunk` (`read_file`'s read-window arguments). Argument misuse
refuses with a status and never as an exception
([query conventions](query-conventions.md#argument-misuse-refuses-with-a-status)).
OS error numbers map onto it:

| Errno | Status |
|---|---|
| `EROFS` | `read_only_fs` |
| `EACCES`, `EPERM` | `permission_denied` |
| `ENOENT` | `not_found` |
| `EEXIST` | `target_exists` |
| `ENOTEMPTY` | `not_empty_directory` |
| `ENOTDIR` | `not_a_directory` |
| anything else | `io_error`, carrying the OS message |

Every mutation logs the path, the operation, and the outcome — success or
failure status — to the server log (journald). The diff an edit returns is
transient; the log is the record of what changed.

## Protection bounds mutations, never reads

The effective protected set is the **built-in minimum** — `/boot`,
`/etc/passwd`, `/etc/shadow`, `/etc/group`, `/etc/gshadow`, always in effect
— unioned with the configured `[protected_paths]` patterns. Configuration
adds protections, it never removes them; an entry that cannot compile fails
startup naming it. A pattern is an anchored, case-sensitive regex and
protects the path it fullmatches plus every descendant; because matching is
anchored, a pattern for `/etc/passwd` does not protect `/etc/passwd-backup`.

- **What protection covers:** create, edit, delete, rename (source and
  destination), the copy destination, chown, and chmod — each refusing with
  `protected_path` and a reason. Reads, listing, stat, and search, including
  content search, stay fully available on protected paths.
- **Both forms are checked:** the path as given and its symlink-resolved
  form — closing the escape in both directions, a symlink resolving into a
  protected area and a protected directory's symlink resolving outward.
- **Recursive operations refuse whole:** a recursive delete, rename, chown,
  or chmod reports `protected_path` naming the violating descendants and
  removes or moves nothing; the traversal does not follow symlinked
  directories. The caller may then operate on the unprotected entries
  individually.
- **Hard-coded rules on top:** `/` is listing-only (every mutation of it,
  including creating entries directly under it, is refused); the server's own
  configuration file refuses deletion and renaming; under `/proc`, `/sys`,
  and `/dev` mutations are allowed only for regular text files under
  `/proc/sys/` and `/sys/` — writes there take an in-place path that carries
  no atomicity guarantee.
- **Special files:** a fifo, socket, or device node refuses mutations and
  content reads with `special_file`; metadata, listing, and name-only search
  over it remain available.

## Reading within bounds

`read_file` has four modes, and no mode is unbounded:

- **full** — the entire content; a file above the 8 MiB full-read limit
  reports `file_too_large` with the size.
- **head / tail** — the first or last N lines (default 20), with a flag
  saying whether more content exists beyond them.
- **range** — N lines starting at a 1-based `start_line`, with their
  positions and flags saying whether content exists before and after. A
  range start beyond the file's last line returns zero lines with a note
  carrying the line count; a start beyond the range scan cap
  (`[read_limits].range_scan_max_bytes`, default 64 MiB) reports
  `file_too_large` with the reason.

Binary content (NUL bytes in the first chunk) reports `is_binary`;
non-UTF-8 reports `invalid_encoding`; a line longer than 4096 characters
comes back truncated with an explicit flag. A blocking pseudo-file
(`/proc/kmsg` and friends) surfaces `read_timeout` on the 5-second budget
instead of hanging the single uvicorn worker. All file I/O runs off the event
loop, so no read stalls the server.

`list_directory` works on the root directory and on directories holding
special files; listing a path that is not a directory reports
`not_a_directory`.

## Mutations

- **`create_path`** creates a file or a directory, recursively with the
  missing parents. Defaults are explicit and never left to the umask: owner
  root, group root, mode 0644 for files and 0755 for directories; optional
  `owner`/`group`/`mode` apply to the created target, and intermediate
  directories keep the default directory mode. An existing target reports
  `target_exists`; a `kind` outside `file` and `directory` reports
  `invalid_kind`, creating nothing.
- **`edit_file`** replaces content either in full (`content`) or through an
  ordered list of exact `old`/`new` replacements. Each `old` must match
  exactly once against the content as modified by the preceding
  replacements: zero matches report `no_match`, several report
  `ambiguous_match` — both without writing. A payload carrying both or
  neither of `content` and `replacements`, or a replacement that is not an
  object with exactly the string keys `old` and `new`, reports
  `invalid_payload` without writing. An edit that changes nothing
  returns an empty diff without rewriting the file. A successful edit
  returns the unified diff; a diff above 2000 lines comes back truncated
  with a flag and the total line count. Writes are **atomic on real
  filesystems** — a concurrent reader observes the old or the new content,
  never a partial one; a write that fails after the old content was read
  leaves the target unchanged and removes its temporary file; a successful
  write preserves the file's mode and owner.
- **`delete_path`** removes a path and returns the list of everything
  removed. A directory is removed only when empty, unless `recursive` is
  set — a non-empty directory without the flag reports
  `not_empty_directory`. A symlink is removed as a link, its target intact.
  Paths are used **literally**: no glob or pattern expansion exists anywhere,
  and `not_found` on a path carrying wildcard characters says so in its
  reason. Every delete response carries the target's `resolved` path — its
  `realpath` at operation time — so a symlinked component's real destination
  is visible, and the audit record carries it too.
- **`rename_path` and `copy_path`** report `target_exists` for an existing
  destination unless `overwrite` is set. A cross-filesystem move falls back
  to copy-then-delete and reports that it was not atomic. Copy resolves
  single-file symlinks to their content, preserves directory symlinks as
  links while recursing (the walk does not cycle), and preserves mode,
  timestamps, and ownership when possible — reporting anything it could not
  preserve.
- **`chown_path` and `chmod_path`** accept names or numeric ids for owner
  and group — an unresolvable name reports `invalid_owner`, as does a
  chown naming neither an owner nor a group — and an octal
  mode outside 0–07777 reports `invalid_mode`. Both support `recursive` for
  directories and act on a symlink's target, as POSIX does.

## Background search

`search_files` launches a search and returns its id immediately; the worker
walks each root — files or directories — **without following symlinked
directories**, in its own thread while the server keeps serving. The `name`
pattern is a case-sensitive unanchored regex matched against full paths; the
`content` pattern matches file lines line by line — when it is empty, no
content is read and every entry matches the name pattern alone; when both
are given, both must
match. A pattern that cannot compile reports `invalid_pattern`; missing or
unreadable roots are surfaced with a reason, never silently skipped.

Results are everything found: per-file problems met during the walk —
unreadable, binary, non-UTF-8, blocking, special, too large — appear as
error records with a reason. Several searches run concurrently, each tracked
independently, with no job-count cap (resource responsibility sits with the
token-authenticated client). Jobs live in the server's memory and die with
it: a status call for an unknown or evicted id reports `not_found`, and a
search already running is never aborted. The sync guard applies at launch: a
search whose roots include a path under the repository base refuses with
`sync_in_progress` while a synchronization runs.

`search_status` reports the phase — `running` (with the paths scanned so
far), `completed`, or `failed` — and paginates matches (each
`{path, type, size, lines, lines_total}`) and errors (each
`{path, status, reason}`) together with their totals. A job that exceeds
its storage cap sets `matches_truncated`/`errors_truncated` with the counts
reached: it never drops results silently. Every response carries
`observed_at` — the server's clock at the response moment, in every state
including `not_found` (the [query conventions](query-conventions.md)
status convention). The job's `started_at` and `finished_at` render
through the project's timestamp convention — host-local ISO-8601 with its
UTC offset — and are `null` while the moment has not happened (a running
job has no `finished_at`; a `not_found` response carries neither).