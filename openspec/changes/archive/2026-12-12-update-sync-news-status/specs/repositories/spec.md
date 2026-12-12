# Spec Delta

## MODIFIED Requirements

### Requirement: The server reports synchronization status

The server SHALL expose a tool that reports the current or most recent
synchronization: whether one is running, which repositories, elapsed time, and
the result when finished. The result SHALL carry an explicit `status` of
`idle` (no synchronization yet), `running`, `success` (the most recent
synchronization finished with every targeted repository ok), or `failed`,
alongside the per-repository results. The tool is read-only and SHALL remain
callable while a synchronization runs.

#### Scenario: Status during a sync

- **WHEN** a client calls sync-status while a synchronization is running
- **THEN** the result reports status `running`, the repository being
  synchronized, and elapsed time

#### Scenario: Status after a sync

- **WHEN** sync-status is called after a synchronization finishes and every
  targeted repository succeeded
- **THEN** the result reports status `success` and a per-repository result

#### Scenario: Status after a failed sync

- **WHEN** sync-status is called after a synchronization finishes with at
  least one targeted repository failed
- **THEN** the result reports status `failed` and the per-repository results
  carrying each repository's outcome

#### Scenario: Status before any sync

- **WHEN** sync-status is called and no synchronization has run since the
  server started
- **THEN** the result reports status `idle` and stays callable

## ADDED Requirements

### Requirement: After a successful sync the server reports unread news

After a synchronization succeeds, the sync-status result SHALL carry a `news`
block: an unread-news snapshot counted once, at completion, across every
configured repository with news — status `unread_news` with the total, a
per-repository breakdown, and an attention-phrased reason, `no_unread_news`,
or `unavailable` with a reason. The snapshot SHALL NOT change on later
polls, and no news block SHALL appear for any other state.

#### Scenario: Unread news arrived with the sync

- **WHEN** sync-status is called after a successful synchronization and at
  least one configured repository carries an unread news item
- **THEN** the result carries a news block with status `unread_news`, the
  total unread count, one breakdown entry per repository with unread items,
  and a reason directing the client to the news tools

#### Scenario: The sync brought no news

- **WHEN** sync-status is called after a successful synchronization and no
  configured repository carries an unread news item
- **THEN** the result carries a news block with status `no_unread_news`

#### Scenario: The count cannot be taken

- **WHEN** the unread-news count fails after a successful synchronization
- **THEN** the result carries a news block with status `unavailable` and a
  reason, and the synchronization's own success status and per-repository
  results are still reported

#### Scenario: The snapshot survives operator reads

- **WHEN** a client polls sync-status repeatedly after a successful
  synchronization and the unread news is marked read in between by another
  tool or by eselect
- **THEN** every poll reports the same news block taken at sync completion

#### Scenario: A failed sync reports no news

- **WHEN** sync-status is called after a failed synchronization
- **THEN** the result carries no news block