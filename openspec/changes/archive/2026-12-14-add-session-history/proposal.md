# Proposal

## Why

mcp-gentoo mutates the Gentoo host as root through two dozen mutation tools,
but nothing durable records what was changed, when, or why. The stderr log is
an operational trace, not an audit journal: it is not organized by a unit of
work, carries no reasons for changes, and is not meant to be read back. A
session history journal under the server's data directory gives the host a
lifecycle audit trail — every successful mutation with its parameters and
result, grouped into sessions (one session per user request), annotated by
the LLM with the purpose behind the changes, with directory names a human
can read even when the service itself is broken.

This change introduces spec-level behavior — one new capability and three
modified ones; `skip_specs` does not apply.

## What Changes

- **New capability `session-history`**: session lifecycle tools
  (`start_session`, `close_session`, `list_sessions`), the journal storage
  under the configurable data directory, the record readers
  (`get_session_record`, `get_session_meta`, `get_session_comment`), and LLM
  annotation (`add_session_comment`).
- **BREAKING — session gate on every host-mutating tool** (~24 tools across
  filesystem, USE flags, package sets, keywords, masks, profiles,
  repositories, and toolchains): a mutation refuses with `no_active_session`
  unless a session is active. Defined once as a shared convention in
  query-conventions, not restated per tool — the `sync_in_progress` precedent.
- **Automatic recording**: a mutation that completes successfully records its
  call — tool, parameters, result, `finished` flag — in the active session's
  journal. Refused calls record nothing. A mutation that applied but whose
  journal write failed reports the audit gap in its result.
- **Async sync finalization**: `sync_status`, on first observing a finished
  synchronization, finalizes the initiating session's record in place; a sync
  that dies with the daemon leaves `finished: false` visibly unfinished.
- **Data-directory configuration**: a new `[paths] data` section (default
  `/var/lib/mcp-gentoo`); the history root `<data>/history` is protected
  automatically from file-tool mutations (reads stay open).
- New docs page, README tools-catalog regeneration, and a `tests/prompts/`
  review per the project rules.

## Capabilities

### New Capabilities

- `session-history`: the host's audit journal — session lifecycle, liveness,
  and restart adoption; the journal layout (session directory,
  `session.json`, `tools_called.json`, comment files); the seven session
  tools; record formats including the `finished` flag and in-place async
  finalization; the data-directory configuration key.

### Modified Capabilities

- `query-conventions`: a new shared convention — host-mutating tools require
  an active session (`no_active_session`), record successful calls in the
  session journal, and report the audit gap when the journal write fails.
- `filesystem-protection`: the configured data directory joins the effective
  protected set — file-tool mutations under it refuse, reads stay open, and
  the protection cannot be removed through configuration.
- `repositories`: `sync-status` finalizes the initiating session's journal
  record on first observation of sync completion; its read-only wording is
  qualified by that one side effect.

## Impact

- **Code**: a new session-history module and registry module; registration in
  `server.py`; a shared gate-and-record hook used by ~24 mutation tools across
  eight registry modules; `config.py` for `[paths]`; `path_protection.py` for
  the data directory; a finalization hook in the sync-status path.
- **Deployment/configuration**: a new `[paths] data` key, documented in
  `deployment/config.example.toml`; the daemon creates the persistent data
  directory at startup.
- **Secrets**: journal records carry tool parameters and results — an
  `edit_file` record carries file content. The exposure class matches debug
  logging: local, admin-owned, and protected from file tools; the deployment
  docs must say so.
- **Logging**: a failed journal write is reported in the tool result and
  logged at warning level (stderr-only, per ADR-0002).
- **Tests**: unit tests for journal mechanics independent of Gentoo and
  Portage; integration coverage for gate and recording; an env-var seam for
  the data directory so the test suites stay isolated (pattern of
  `MCP_GENTOO_SYNC_PID_FILE`).
- **Environment constraint, verified on the target host**: Python's
  `os.stat` exposes no create/birth time — `st_birthtime` is absent and
  `st_ctime` is inode-change time. Liveness therefore keys on the sortable
  session-directory name (lexicographic equals chronological) plus file
  `mtime`, never on create time.
- **Docs**: a new `docs/session-history.md` page, a README tools-catalog row
  and block, and the `tests/prompts/` coverage review.