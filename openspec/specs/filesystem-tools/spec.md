# filesystem-tools Specification


## Purpose

The file and directory operation tool surface: metadata, listing, background
search, content reading, editing with a returned diff, creation, deletion,
rename, copy, ownership and permission changes, and mount listing — every
failure classified into a status with a readable reason.

## Requirements

### Requirement: The server reports a path's metadata

The stat tool SHALL report a path's type, size, mode, owner, group, and
modification time. It SHALL follow symlinks and report the target's metadata.
Metadata reporting is a read: protected, special, and system paths SHALL stay
statable. Owner and group SHALL be reported by name when resolvable, and by
numeric id with a note otherwise.

#### Scenario: A regular file is stat'ed

- **WHEN** the stat tool is called on a regular file
- **THEN** the result carries type, size, mode, owner, group, and modification time

#### Scenario: A symlink is stat'ed

- **WHEN** the stat tool is called on a symlink
- **THEN** the result describes the link's target

#### Scenario: A protected path is stat'ed

- **WHEN** the stat tool is called on a path under a protected pattern
- **THEN** the result is returned in full — reads are never restricted

### Requirement: The server lists a directory's immediate contents

The list tool SHALL return a directory's immediate children — each with name,
type, and, for files, size — sorted deterministically and paginated with
offset, limit, and total per query-conventions. Listing is a read and SHALL
work on protected paths, on the root directory, and on directories holding
special files. Listing a path that is not a directory SHALL report
`not_a_directory`.

#### Scenario: A large directory is listed

- **WHEN** the list tool is called on a directory with more entries than one page carries
- **THEN** the result carries the first page and the total

#### Scenario: A protected directory is listed

- **WHEN** the list tool is called on a protected directory
- **THEN** the entries are returned in full

#### Scenario: A file is listed as a directory

- **WHEN** the list tool is called on a regular file
- **THEN** the tool reports `not_a_directory` with a reason

### Requirement: The server reads file content in full, by head and tail lines, or by middle range

The read tool SHALL return a file's entire content, its first or last N lines (head and tail, configured default 20), or a middle range starting at a 1-based line for N lines, reporting the lines returned, their positions, and whether content exists beyond them. A read above the documented size limit SHALL report `file_too_large` with the size; a range start beyond the scan cap reports the same status with the reason. Binary SHALL report `is_binary`; non-UTF-8 SHALL report `invalid_encoding`.

#### Scenario: A small text file is read in full

- **WHEN** the read tool is called in full mode on a small text file
- **THEN** the entire content is returned

#### Scenario: The head of a file is read

- **WHEN** the read tool is called in head mode with N lines
- **THEN** the first N lines are returned with a flag saying whether more exists

#### Scenario: A middle range of a file is read

- **WHEN** the read tool is called in range mode with a start line and N lines
- **THEN** the N lines starting at that line are returned with their positions and flags saying whether content exists before and after them

#### Scenario: A range starts past the end of the file

- **WHEN** the range's start line is beyond the file's last line
- **THEN** the tool returns zero lines with a note carrying the file's line count

#### Scenario: A range starts beyond the scan cap

- **WHEN** the range start lies beyond the documented scan cap of a huge file
- **THEN** the tool reports `file_too_large` with the reason

#### Scenario: A binary file is read

- **WHEN** the read tool is called on a file whose first chunk carries NUL bytes
- **THEN** the tool reports `is_binary` with a reason

#### Scenario: A huge file is read in full

- **WHEN** a full read is requested for a file above the documented size limit
- **THEN** the tool reports `file_too_large` with the file's size

#### Scenario: A blocking pseudo-file is read

- **WHEN** the read tool is called on a path under `/proc` that blocks on read
- **THEN** the tool reports `read_timeout` with a reason

#### Scenario: A line exceeds the per-line cap

- **WHEN** the read tool returns a line longer than the documented per-line cap
- **THEN** the line comes back truncated with an explicit flag
### Requirement: Search runs in the background with concurrent jobs

The server SHALL run file searches as background jobs: launching a search
SHALL return a search id immediately, and a status call by that id SHALL
report the job's state, progress, and a page of results. Several searches
SHALL run concurrently, each tracked independently under its own id. Jobs
live in memory and die with the server; a status call for an unknown or
expired id SHALL report `not_found`.

#### Scenario: A search is launched

- **WHEN** the search tool is called with valid roots
- **THEN** a search id is returned immediately and the search runs in the background

#### Scenario: Two searches run at once

- **WHEN** two searches are launched before the first finishes
- **THEN** both are tracked independently and both report progress and results

#### Scenario: An unknown search id is polled

- **WHEN** the status tool is called with an id the server does not know
- **THEN** the tool reports `not_found` with a reason

### Requirement: Search matches by name and, optionally, by content

A search SHALL take root paths (files or directories) and an optional name
pattern following the query-conventions grammar — case-sensitive unanchored
regex, `invalid_pattern` when it cannot compile. The name pattern SHALL match
each entry's full path; empty matches all. An optional content pattern SHALL
search file contents line by line; empty reads nothing. Missing or unreadable
roots SHALL be surfaced with a reason, not dropped. A root walk SHALL not
follow symlinked directories.

#### Scenario: A name-only search runs

- **WHEN** a search is launched without a content pattern
- **THEN** roots are walked and entries are matched against their full paths
  without reading content

#### Scenario: A content search runs

- **WHEN** a search is launched with a content pattern
- **THEN** regular files whose lines match are returned with their matching lines

#### Scenario: An invalid pattern is passed

- **WHEN** a search is launched with a pattern that cannot compile
- **THEN** the launch reports `invalid_pattern` with a reason

#### Scenario: A root does not exist

- **WHEN** a search is launched with a missing root among valid ones
- **THEN** the missing root is surfaced with a reason and the search proceeds on the rest

### Requirement: Search results surface everything found

Search results SHALL paginate with offset, limit, and total per
query-conventions. Per-file problems met during a search — unreadable,
binary, non-UTF-8, blocking, special — SHALL be listed with a reason rather
than dropped. When stored matches exceed the job's memory cap, the job SHALL
report truncation and the count reached, never dropping matches silently.

#### Scenario: Matches exceed one page

- **WHEN** a completed job has more matches than one page carries
- **THEN** the status call returns a page and the total

#### Scenario: An unreadable file is met during a search

- **WHEN** a search walk hits a file it cannot read
- **THEN** the file appears in the results with the reason it was skipped

#### Scenario: Matches exceed the memory cap

- **WHEN** a job stores more matches than its cap allows
- **THEN** the job reports truncation and the number of matches stored

### Requirement: The server edits a file by full replacement or exact replacements

The edit tool SHALL replace a file's content either in full (a `content`
parameter) or through an ordered list of exact `old`/`new` replacements. Each
`old` SHALL match exactly once against the content as modified by preceding
replacements; zero matches SHALL report `no_match` and several SHALL report
`ambiguous_match`, both without writing. An edit that changes nothing SHALL
return an empty diff without rewriting the file.

#### Scenario: A replacement is applied

- **WHEN** an edit carries one replacement whose `old` matches exactly once
- **THEN** the file content is updated accordingly

#### Scenario: The old text matches twice

- **WHEN** an edit carries a replacement whose `old` matches more than once
- **THEN** the tool reports `ambiguous_match` and leaves the file unchanged

#### Scenario: The old text is absent

- **WHEN** an edit carries a replacement whose `old` matches zero times
- **THEN** the tool reports `no_match` and leaves the file unchanged

#### Scenario: An edit changes nothing

- **WHEN** an edit would produce content identical to the current content
- **THEN** an empty diff is returned and the file is not rewritten

### Requirement: Malformed edit payloads are refused

The edit tool SHALL refuse a payload that carries both or neither of `content` and `replacements`, or a replacement that is not an object with exactly the string keys `old` and `new`, with `invalid_payload` and a readable reason, without writing.

#### Scenario: An ambiguous payload refuses

- **WHEN** an edit carries both `content` and `replacements`, or neither
- **THEN** the tool reports `invalid_payload` stating that exactly one is required, and the file is unchanged

#### Scenario: A malformed replacement refuses

- **WHEN** an edit carries a replacement that is not an object with exactly the string keys `old` and `new`
- **THEN** the tool reports `invalid_payload` naming the malformed element, and the file is unchanged

### Requirement: The server returns the unified diff of an edit

A successful edit SHALL return the unified diff between the old and the new
content. A diff exceeding the documented cap SHALL be returned truncated with
an explicit flag and the total line count.

#### Scenario: A replacement produces a diff

- **WHEN** an edit succeeds
- **THEN** the result carries the unified diff showing the changed lines

#### Scenario: A huge diff exceeds the cap

- **WHEN** an edit's diff exceeds the documented cap
- **THEN** the diff is returned truncated with a flag and the total line count

### Requirement: File writes are atomic on real filesystems

A write that succeeds SHALL be atomic on a real filesystem: a concurrent
reader SHALL observe either the old or the new content, never a partial one.
A write that fails after the old content has been read SHALL leave the target
file unchanged and remove its temporary file. Writes under procfs and sysfs
take an in-place path that carries no atomicity guarantee.

#### Scenario: A failed write leaves the original intact

- **WHEN** an edit fails after reading the old content but before the replace step
- **THEN** the file still carries its old content and no temporary file is left behind

#### Scenario: A successful write is whole

- **WHEN** an edit succeeds on a real filesystem
- **THEN** the file carries the complete new content with its mode and owner preserved

### Requirement: The server creates paths with explicit defaults

The create tool SHALL create a file or a directory, directories recursively
with their missing parents. Created paths SHALL default to owner root, group
root, mode 0644 for files and 0755 for directories; optional owner, group,
and mode parameters apply to the created target, and intermediate directories
keep the default directory mode. Permissions are set explicitly, never left
to the umask. An existing target SHALL report `target_exists`.

#### Scenario: A file is created with defaults

- **WHEN** the create tool is called on a new file path without ownership parameters
- **THEN** the file exists with mode 0644 owned by root:root

#### Scenario: A nested directory is created

- **WHEN** the create tool is called on a directory path whose parents are missing
- **THEN** the missing parents and the directory are created with mode 0755

#### Scenario: Create meets an existing target

- **WHEN** the create tool is called on a path that already exists
- **THEN** the tool reports `target_exists` with a reason

### Requirement: An unknown create kind is refused

The create tool SHALL refuse a `kind` outside `file` and `directory` with `invalid_kind` and a reason naming the accepted kinds, creating nothing.

#### Scenario: An unknown kind refuses

- **WHEN** the create tool is called with a `kind` outside `file` and `directory`
- **THEN** the tool reports `invalid_kind` naming the accepted kinds, and nothing is created

### Requirement: Deletion is recursive only on request and reports what was removed

The delete tool SHALL remove a path and return the list of everything
removed. A directory SHALL be removed only when empty, unless the recursive
flag is set; a non-empty directory without the flag SHALL report
`not_empty_directory`. A symlink SHALL be removed as a link, leaving its
target intact.

#### Scenario: A directory tree is deleted recursively

- **WHEN** the delete tool is called on a non-empty directory with the recursive flag
- **THEN** the tree is removed and the result lists what was removed

#### Scenario: A non-empty directory is deleted without the flag

- **WHEN** the delete tool is called on a non-empty directory without the recursive flag
- **THEN** the tool reports `not_empty_directory` with a reason

#### Scenario: A symlink is deleted

- **WHEN** the delete tool is called on a symlink
- **THEN** the link is removed and its target is untouched

### Requirement: Deletion is literal-path-only and reports the resolved destination

The delete tool SHALL use the given path literally — no glob or pattern
expansion exists anywhere, and `not_found` on a path carrying wildcard
characters SHALL say so in its reason. Every delete response SHALL carry
the target's `resolved` path — its `realpath` at operation time — so a
symlinked component's real destination is visible, and the audit journal
SHALL record it as well.

#### Scenario: A pattern-like path is not expanded

- **WHEN** the delete tool is called with a path carrying `*` and no file exists under that literal name
- **THEN** the tool reports `not_found` with a reason stating that paths are used literally and no pattern expansion exists

#### Scenario: A file literally named with a wildcard is deleted by name

- **GIVEN** a file whose name literally contains `*`
- **WHEN** the delete tool is called with that file's full literal path
- **THEN** the file is removed

#### Scenario: The resolved destination is reported

- **GIVEN** a directory component of the target path is a symlink pointing elsewhere
- **WHEN** the delete tool is called on a path under it
- **THEN** the response carries the target's resolved `realpath` and the audit record carries it too

### Requirement: Rename and copy carry an overwrite flag

The rename tool SHALL move a path; the copy tool SHALL duplicate a file or a
directory tree. Both SHALL report `target_exists` for an existing destination
unless the overwrite flag is set. A cross-filesystem move SHALL fall back to
copy-then-delete and report that it was not atomic. Copy SHALL resolve
single-file symlinks to their content, preserve directory symlinks as links
while recursing, and preserve mode, timestamps, and ownership when possible,
reporting anything it could not preserve.

#### Scenario: A rename overwrites with the flag

- **WHEN** a rename targets an existing destination with the overwrite flag
- **THEN** the destination is replaced by the source

#### Scenario: A rename meets an existing destination without the flag

- **WHEN** a rename targets an existing destination without the overwrite flag
- **THEN** the tool reports `target_exists` with a reason

#### Scenario: A move crosses filesystems

- **WHEN** a rename moves a path to a destination on another filesystem
- **THEN** the move completes via copy-then-delete and the result notes it was not atomic

#### Scenario: A tree with symlinked directories is copied

- **WHEN** the copy tool recurses into a directory holding symlinked directories
- **THEN** the symlinks are preserved as links and the walk does not cycle

### Requirement: Ownership and permissions are set by name, id, or mode, optionally recursively

The chown tool SHALL set a path's owner and group, accepting names or numeric
ids; an unresolvable name SHALL report `invalid_owner`. The chmod tool SHALL
set a path's mode from an octal value; a mode outside 0–07777 SHALL report
`invalid_mode`. Both SHALL support a recursive flag for directories and SHALL
act on a symlink's target, as POSIX does.

#### Scenario: Ownership is set by name

- **WHEN** the chown tool is called with an existing user name
- **THEN** the path's owner changes accordingly

#### Scenario: An unknown user is named

- **WHEN** the chown tool is called with a name absent from the user database
- **THEN** the tool reports `invalid_owner` with a reason

#### Scenario: Permissions are set recursively

- **WHEN** the chmod tool is called on a directory with the recursive flag
- **THEN** the mode applies to the directory and its subtree

### Requirement: A chown naming neither owner nor group is refused

The chown tool SHALL refuse a call naming neither an owner nor a group with `invalid_owner` and a reason stating that an owner and/or a group is required, changing nothing.

#### Scenario: A chown without a target identity refuses

- **WHEN** the chown tool is called with neither an owner nor a group
- **THEN** the tool reports `invalid_owner` stating that an owner and/or a group is required, and the ownership is unchanged

### Requirement: The server lists mount points from the kernel mount table

The server SHALL list mount points — mount point, source, filesystem type,
and read-only flag — parsed from the kernel's mount info, paginated per
query-conventions. Listing mounts is a system read: it SHALL remain callable
during a synchronization and on protected paths.

#### Scenario: Mounts are listed

- **WHEN** the list_mounts tool is called
- **THEN** every mount point is reported with source, type, and read-only flag

#### Scenario: Mounts are listed during a sync

- **WHEN** the list_mounts tool is called while a synchronization runs
- **THEN** the tool proceeds normally

### Requirement: Path arguments must be fully specified absolute paths

Every tool SHALL require absolute paths. A relative, empty, or NUL-containing
path argument SHALL report `invalid_path` with a reason. A path carrying a
`.` or `..` component SHALL report `invalid_path` the same way — such paths
are refused, never silently collapsed, so a crafted path is visible at the
door.

#### Scenario: A relative path is passed

- **WHEN** a tool is called with a relative path argument
- **THEN** the tool reports `invalid_path` with a reason

#### Scenario: A path with a parent reference is refused

- **WHEN** a tool is called with a path carrying a `.` or `..` component
- **THEN** the tool reports `invalid_path` with a reason and never rewrites or collapses the path

### Requirement: Mutations of special files are refused

A path that is neither a regular file nor a directory — a fifo, socket, or
device node — SHALL report `special_file` when a mutation targets it, and so
SHALL reading or editing the special file itself. Metadata, listing, and
name-only search over such paths remain available.

#### Scenario: A device node is deleted

- **WHEN** the delete tool is called on a device node
- **THEN** the tool reports `special_file` with a reason

#### Scenario: A fifo is stat'ed

- **WHEN** the stat tool is called on a fifo
- **THEN** the metadata is returned — only mutations and content reads are refused

### Requirement: Failures carry a classified status and a reason

Every failed operation SHALL return a status from the filesystem set —
`protected_path`, `not_found`, `target_exists`, `not_empty_directory`,
`not_a_directory`, `is_binary`, `invalid_encoding`, `invalid_pattern`,
`invalid_path`, `invalid_owner`, `invalid_mode`, `invalid_kind`,
`invalid_payload`, `special_file`, `read_timeout`, `file_too_large`,
`no_match`, `ambiguous_match`, `read_only_fs`, `permission_denied`,
`io_error` — or the shared `sync_in_progress` or `invalid_chunk` — with a
human- and LLM-readable reason.

#### Scenario: An operation fails

- **WHEN** any tool call fails
- **THEN** the result carries a status from the filesystem set and a readable reason

### Requirement: OS error numbers map onto statuses

The server SHALL map OS error numbers onto statuses: `EROFS` to
`read_only_fs`, `EACCES` and `EPERM` to `permission_denied`, `ENOENT` to
`not_found`, `EEXIST` to `target_exists`, `ENOTEMPTY` to
`not_empty_directory`, `ENOTDIR` to `not_a_directory`; unmapped errors SHALL
report `io_error` carrying the OS message.

#### Scenario: A write meets a read-only mount

- **WHEN** a mutation fails with a read-only filesystem error
- **THEN** the tool reports `read_only_fs` with the OS message as the reason

### Requirement: Mutations are audited to the log

Every mutation tool SHALL log the path, the operation, and the outcome —
success or failure status — to the server log. The diff an edit returns is
transient; the log is the record of what changed.

#### Scenario: A successful edit is logged

- **WHEN** an edit succeeds
- **THEN** a log record carries the path, the operation, and the outcome
