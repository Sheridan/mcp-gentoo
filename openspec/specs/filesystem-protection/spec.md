# filesystem-protection Specification


## Purpose

The protection model that bounds filesystem mutations: configured and
built-in protected-path patterns, the hard-coded rules for the root
directory, the server's own configuration, and pseudo-filesystems, and the
matching semantics that bind them to every mutation tool.

## Requirements

### Requirement: Protected patterns come from configuration

The server SHALL load protected-path patterns from an optional
`[protected_paths]` configuration section — a `patterns` array of non-empty,
case-sensitive regular expressions within the documented length cap. Every
entry SHALL compile at startup; a pattern that cannot compile, a wrong-typed
value, or an over-long entry SHALL fail startup with a configuration error
naming it.

#### Scenario: The section is absent

- **WHEN** the configuration carries no `[protected_paths]` section
- **THEN** the server starts and only the built-in minimum protects paths

#### Scenario: A valid pattern is configured

- **WHEN** the configuration carries a compilable pattern
- **THEN** the pattern joins the effective protected set at startup

#### Scenario: An invalid pattern is configured

- **WHEN** the configuration carries a pattern that cannot compile
- **THEN** the server fails to start with a configuration error naming the entry

### Requirement: The built-in minimum is always in effect

The built-in patterns `/boot`, `/etc/passwd`, `/etc/shadow`, `/etc/group`,
and `/etc/gshadow` SHALL always be in effect and cannot be removed through
configuration; the effective protected set is their union with the configured
entries.

#### Scenario: A built-in is targeted for removal

- **WHEN** the configuration is written so as to omit the built-ins
- **THEN** they remain in effect — configuration adds protections, it never removes them

#### Scenario: A built-in path is mutated with an empty configuration

- **WHEN** a mutation targets `/etc/shadow` and no `[protected_paths]` entries are configured
- **THEN** the tool reports `protected_path` — the built-in minimum is in effect

### Requirement: A pattern protects its path and every descendant

A path SHALL be protected when any effective pattern fullmatches it or
fullmatches one of its ancestor directories. A pattern matching a directory
therefore protects the whole subtree below it, and a pattern matching a file
protects exactly that file — matching is anchored, so a pattern for
`/etc/passwd` does not protect `/etc/passwd-backup`.

#### Scenario: A directory pattern protects its subtree

- **WHEN** `/boot` is in the effective set and a mutation targets `/boot/grub/initramfs`
- **THEN** the mutation is refused — the ancestor `/boot` matches the pattern

#### Scenario: Anchoring avoids the prefix trap

- **WHEN** `/etc/passwd` is in the effective set and a mutation targets `/etc/passwd-backup`
- **THEN** the mutation is not refused by that pattern

#### Scenario: Case differs

- **WHEN** a pattern matches a path only with different letter case
- **THEN** the path is not protected — matching is case-sensitive

### Requirement: Protection covers mutations, never reads

Protection SHALL refuse mutations — create, edit, delete, rename (source and
destination), copy destination, chown, and chmod — while reads, listing,
stat, and search, including content search, SHALL remain available on
protected paths. Every mutation tool SHALL apply the check before touching
the filesystem, from one shared rule rather than per-tool copies.

#### Scenario: A protected file is edited

- **WHEN** an edit targets a protected file
- **THEN** the tool reports `protected_path` with a reason and writes nothing

#### Scenario: A protected file is read

- **WHEN** a read targets a protected file
- **THEN** the content is returned in full

#### Scenario: Search spans a protected path

- **WHEN** a search whose roots include a protected directory runs
- **THEN** the protected paths appear in the results

### Requirement: Recursive operations refuse protected descendants whole

A recursive mutation of a directory — recursive delete, rename, chown, or
chmod — SHALL refuse the whole operation with `protected_path` when any
descendant is protected, reporting the violating descendants. The traversal
SHALL not follow symlinked directories. The caller may then operate on the
unprotected entries individually.

#### Scenario: A recursive delete meets a protected file

- **WHEN** a recursive delete targets a directory containing a protected file
- **THEN** the tool reports `protected_path` naming the violating descendant and removes nothing

#### Scenario: The unprotected children are removed individually

- **WHEN** after such a refusal the caller deletes an unprotected child without recursion over the whole tree
- **THEN** the child is removed, provided it and its ancestors are unprotected

#### Scenario: A directory with protected descendants is renamed

- **WHEN** a rename targets a directory containing a protected descendant
- **THEN** the tool reports `protected_path` and the directory is not moved

### Requirement: The root directory is listing-only

The `/` directory SHALL refuse every mutation — deleting or renaming it,
changing its permissions or ownership, and creating entries directly under it
— with `protected_path` naming the hard-coded rule. Listing, stat, reading,
and searching with `/` as a root SHALL remain callable.

#### Scenario: The root is deleted

- **WHEN** a mutation tool targets `/`
- **THEN** the tool reports `protected_path` naming the root-directory rule

#### Scenario: An entry is created directly under the root

- **WHEN** the create tool is called on a new top-level path such as `/opt-new`
- **THEN** the tool reports `protected_path` naming the root-directory rule

#### Scenario: The root is listed

- **WHEN** the list tool is called on `/`
- **THEN** the entries are returned

### Requirement: The server's own configuration file is protected from deletion and renaming

The file the server loaded its configuration from SHALL refuse deletion and
renaming with `protected_path`. Editing, chmod, and chown of that file remain
governed by the ordinary protection rules.

#### Scenario: The own configuration is deleted

- **WHEN** a delete tool targets the loaded configuration file
- **THEN** the tool reports `protected_path` naming the own-config rule

#### Scenario: The own configuration is renamed

- **WHEN** a rename tool targets the loaded configuration file
- **THEN** the tool reports `protected_path` naming the own-config rule

#### Scenario: The own configuration is edited

- **WHEN** an edit tool targets the loaded configuration file and no protection rule covers it
- **THEN** the edit proceeds under the ordinary rules

### Requirement: Pseudo-filesystem mutations are limited to kernel-tunable text files

Under `/proc`, `/sys`, and `/dev`, listing, stat, reading, and searching
SHALL remain available, and mutations SHALL be allowed only for regular text
files under `/proc/sys/` and `/sys/`. A mutation of any other path under
these trees SHALL report `protected_path` naming the pseudo-filesystem rule;
mutations of special files such as device nodes report `special_file`.

#### Scenario: A sysctl value is edited

- **WHEN** an edit targets a regular text file under `/proc/sys/`
- **THEN** the edit proceeds through the in-place write path

#### Scenario: A file is created under /proc

- **WHEN** the create tool targets a new path under `/proc` outside `/proc/sys/`
- **THEN** the tool reports `protected_path` naming the pseudo-filesystem rule

#### Scenario: A device node is chmod'ed

- **WHEN** the chmod tool targets a device node under `/dev`
- **THEN** the tool reports `special_file` with a reason

### Requirement: Protection checks the path as given and its resolved form

A mutation SHALL be refused when the target path as given, or its
symlink-resolved form, matches a protection rule. This closes the escape
where an unprotected path resolves into a protected area.

#### Scenario: A symlink resolves into a protected file

- **WHEN** an edit targets a symlink under an unprotected directory whose resolved form is a protected file
- **THEN** the tool reports `protected_path` with a reason

#### Scenario: A symlink under a protected directory resolves outward

- **WHEN** a mutation targets a symlink inside a protected directory whose resolved form lies outside it
- **THEN** the tool reports `protected_path` — the given form matches the protection rule

### Requirement: The data directory is protected from file-tool mutations

The configured data directory — `[paths] data`, default `/var/lib/mcp-gentoo`
— SHALL join the effective protected set for every file mutation tool:
mutations targeting it or anything beneath SHALL refuse with `protected_path`;
reads, listing, stat, and search remain open. The protection is automatic,
cannot be removed through configuration, and follows the configured directory.

#### Scenario: A journal record is edited through a file tool

- **WHEN** an edit tool targets a file under the journal root
- **THEN** the tool reports `protected_path` and writes nothing

#### Scenario: A session directory is deleted through a file tool

- **WHEN** a recursive delete tool targets a session directory under the data
  directory
- **THEN** the tool reports `protected_path` and removes nothing

#### Scenario: A journal record is read

- **WHEN** a read tool targets a file under the journal root
- **THEN** the content is returned in full

#### Scenario: A comment is added through a session tool

- **WHEN** `add_session_comment` writes a comment under the journal root
- **THEN** the comment is stored — the dedicated tool is not subject to the
  file-tool protection
