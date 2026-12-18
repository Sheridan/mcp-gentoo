# news Specification

## Purpose

Browsing the host's GLEP 42 news: every item shipped in a repository's
`metadata/news` directory can be listed, read, and counted, and each item's
read state is managed in the shared Gentoo news state files that eselect
and emerge also use.

## Requirements

### Requirement: list_news enumerates every news item on disk

The server SHALL provide a `list_news` tool that enumerates every GLEP 42
news item — every subdirectory of a repository's `metadata/news` directory —
in the named repository, or in every configured repository when none is
named. Each entry SHALL carry the repository, the item name, the posted
date, the title, the read state, and the relevance flag. Entries SHALL be
sorted newest first (posted date, then item name) and paginated with
`offset`/`limit` and a `total`.

#### Scenario: News across several repositories

- **WHEN** a client calls `list_news` without naming a repository
- **THEN** the result carries the items of every configured repository that has a `metadata/news` directory
- **AND** each entry names its repository

#### Scenario: A single repository

- **WHEN** a client calls `list_news` naming one installed repository
- **THEN** the result carries only that repository's items

#### Scenario: Sync artifacts beside the items

- **WHEN** a repository's `metadata/news` directory holds files that are not item subdirectories — `Manifest`, `README`, timestamp files
- **THEN** those files are not listed as items

#### Scenario: Pages are stable

- **WHEN** the item count exceeds the requested limit
- **THEN** the result carries the first page and the `total`
- **AND** advancing the `offset` reaches the remaining entries in the same newest-first order

### Requirement: Unreadable items are listed with a reason

An item whose text file cannot be read or parsed — no language file present,
an invalid `News-Item-Format`, a malformed header — SHALL still appear in
`list_news` and in the counts, carrying the reason. Its date and title SHALL
fall back to the date prefix and name of the item directory when the header
is unavailable.

#### Scenario: An item without a readable text file

- **WHEN** an item directory holds no readable item text file
- **THEN** `list_news` lists the entry with a reason instead of dropping it

#### Scenario: An item with an invalid format declaration

- **WHEN** an item declares an unknown `News-Item-Format`
- **THEN** `list_news` lists the entry and reports the validity problem as the reason

### Requirement: Read state derives from the shared state lists

An item SHALL be reported read when its name appears in the repository's
read-state list — `news-<repo>.read` under `/var/lib/gentoo/news` — and
unread otherwise, including when the item appears in neither state list.
Names in a state list whose item no longer exists on disk SHALL be ignored
by listing and counting.

#### Scenario: An item marked by eselect or emerge

- **WHEN** an item's name sits in the repository's `news-<repo>.read` file
- **THEN** `list_news` reports the item as read

#### Scenario: A never-tracked item

- **WHEN** an item exists on disk and appears in no state list
- **THEN** `list_news` reports the item as unread

#### Scenario: State outlives the item

- **WHEN** a repository sync removes an item whose name still sits in a state list
- **THEN** listing and counting ignore the stale name

### Requirement: list_news reports per-item relevance

Each entry SHALL carry whether the item is relevant to the host: its GLEP
42 `Display-If-Installed`, `Display-If-Profile`, and `Display-If-Keyword`
restrictions matched against the installed packages, the active profile, and
the architecture. An item without restrictions SHALL be relevant. An
optional relevance parameter SHALL narrow the listing; an omitted parameter
SHALL yield every item — relevance is reported, never enforced silently.

#### Scenario: An unrestricted item

- **WHEN** an item declares no display restrictions
- **THEN** the entry is relevant

#### Scenario: A restricted item that does not match the host

- **WHEN** an item's `Display-If-Installed` names a package the host does not have
- **THEN** the entry is reported not relevant

#### Scenario: The relevance filter

- **WHEN** a client calls `list_news` asking only for relevant items
- **THEN** the result carries only relevant entries
- **AND** the same call without the parameter carries every item

### Requirement: News tools report unknown repositories and invalid item names

A news tool given a repository name that matches no repository configured on
the host SHALL report `repository_not_found` with a reason, never an empty
or partial result. `read_news` given an item name that is not a single path
component — empty, containing `/`, or beginning with `.` — SHALL report
`invalid_item_name` with a reason without touching the filesystem.

#### Scenario: An unconfigured repository

- **WHEN** a client calls any news tool naming a repository that is not configured on the host
- **THEN** the result reports `repository_not_found` with a reason

#### Scenario: A traversal-shaped item name

- **WHEN** a client calls `read_news` with an item name containing a path separator
- **THEN** the result reports `invalid_item_name` with a reason

### Requirement: read_news returns an item's header and body

The server SHALL provide a `read_news` tool that takes a repository and an
item name and returns the item's parsed GLEP 42 header fields — `Title`,
`Author`, `Posted`, `Revision`, `News-Item-Format` — and the body text. A
name resolving to no item on disk SHALL report `item_not_found` with a
reason. Reading SHALL NOT change the read state.

#### Scenario: Reading an item

- **WHEN** a client calls `read_news` for an existing item
- **THEN** the result carries the header fields and the body text
- **AND** the state lists are unchanged afterwards

#### Scenario: An unknown item

- **WHEN** a client calls `read_news` for a name absent from the repository's `metadata/news` directory
- **THEN** the result reports `item_not_found` with a reason

#### Scenario: An invalid item still reads

- **WHEN** a client calls `read_news` for an item whose header is malformed
- **THEN** the result carries the item's text and the validity problem as a reason

### Requirement: read_news selects the item's language

The `read_news` language parameter SHALL select the item's language file, defaulting to the configured language — English in the shipped configuration. When the requested language file is absent, the English file SHALL be served and the fallback reported. A language tag that is not a single path component — empty, containing `/`, or beginning with `.` — SHALL be reported as `invalid_language` with a reason, never resolved against the filesystem.

#### Scenario: The requested language is missing

- **WHEN** a client requests a language the item does not ship
- **THEN** the English text is served and the fallback is reported

#### Scenario: A traversal-shaped language tag

- **WHEN** a client requests a language containing a path separator or a leading dot
- **THEN** the result reports `invalid_language` with a reason
### Requirement: mark_news_read marks items read

The server SHALL provide a `mark_news_read` tool that takes a repository and
one or more item names and moves each item present on disk into the
repository's read-state list, removing it from the unread list when present.
Marking an already-read item SHALL succeed without further change. An item
not present on disk SHALL be reported as a failure with a reason without
preventing the other items. The result SHALL report the outcome per item.

#### Scenario: Marking an unread item

- **WHEN** a client marks an item that `list_news` reports unread
- **THEN** the item is reported read afterwards
- **AND** its name no longer appears in the unread-state list

#### Scenario: Marking is idempotent

- **WHEN** a client marks an item that is already read
- **THEN** the call succeeds and the item is reported read

#### Scenario: A batch with one unknown item

- **WHEN** a client marks two existing items and one name absent from disk
- **THEN** the two items are marked
- **AND** the absent name is reported as `item_not_found` with a reason

### Requirement: mark_news_unread marks items unread

The server SHALL provide a `mark_news_unread` tool that mirrors
`mark_news_read`: each item present on disk moves into the repository's
unread-state list, removed from the read list when present; marking an
already-unread item succeeds without further change; an item not present on
disk is reported as a failure with a reason without preventing the other
items; the result reports the outcome per item.

#### Scenario: Marking a read item unread

- **WHEN** a client marks an item that is reported read
- **THEN** the item is reported unread afterwards
- **AND** its name appears in the unread-state list and not in the read-state list

#### Scenario: Marking is idempotent

- **WHEN** a client marks an item that is already unread
- **THEN** the call succeeds and the item is reported unread

### Requirement: State writes stay compatible with eselect and emerge

Mark operations SHALL mutate the same state files the host's eselect news
module reads and writes — `news-<repo>.read` and `news-<repo>.unread` under
`/var/lib/gentoo/news` — and SHALL leave the `.skip` bookkeeping file
untouched. Missing state files and the state directory SHALL be created with
GLEP 42 ownership: root-owned, in the portage group, group-writable. After a
mark call, `eselect news` SHALL observe the new state.

#### Scenario: First mark on a pristine repository

- **WHEN** a client marks an item in a repository that has no state files yet
- **THEN** the state files are created root-owned, portage-grouped, and group-writable
- **AND** the item is reported read

#### Scenario: eselect observes the change

- **WHEN** an item is marked read through the tool
- **THEN** `eselect news list` reports the item as read

#### Scenario: The skip bookkeeping survives

- **WHEN** a mark call rewrites the state lists
- **THEN** the repository's `.skip` file content is unchanged

### Requirement: Mark tools require an active session and journal their marks

`mark_news_read` and `mark_news_unread` move names between the repository's GLEP 42 state lists under `/var/lib/gentoo/news` — persistent host state written under the Portage lock. They SHALL follow the query-conventions session-gate convention: refusing with `no_active_session` when no session is active, and recording each successful mark in the session journal.

#### Scenario: A mark without a session is refused

- **WHEN** a client calls `mark_news_read` or `mark_news_unread` while no session is active
- **THEN** the result reports `no_active_session` and no state list is modified

#### Scenario: A mark is journaled

- **GIVEN** an active session
- **WHEN** `mark_news_read` succeeds
- **THEN** the session journal carries the call record with the applied and rejected items

### Requirement: The count tools report per-repository and total counts

The server SHALL provide `count_unread_news` and `count_read_news` tools
reporting, per repository and in total, how many on-disk items are unread —
not in the read-state list — or read — in it. A repository without a
`metadata/news` directory SHALL be omitted; an optional repository parameter
narrows the report. Items whose text fails to parse SHALL be counted. Per
repository, the unread and read counts SHALL sum to the number of items on
disk.

#### Scenario: Counts match the listing

- **WHEN** a client calls both count tools on a host with read and unread items
- **THEN** each repository's unread and read counts match the states `list_news` reports
- **AND** the totals equal the sum over repositories

#### Scenario: A repository without news

- **WHEN** a configured repository has no `metadata/news` directory
- **THEN** the count report omits that repository

#### Scenario: An unparseable item is still counted

- **WHEN** an item on disk fails to parse
- **THEN** the counts include it
