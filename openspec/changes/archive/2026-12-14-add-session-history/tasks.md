# Tasks

## 1. Configuration and data directory

- [x] 1.1 Add the `[paths]` configuration section to `src/mcp_gentoo/config.py`:
  `data` key, default `/var/lib/mcp-gentoo`, wrong-typed or non-absolute value
  fails startup naming the key, env-var override `MCP_GENTOO_DATA_DIR`
  (mirroring `MCP_GENTOO_SYNC_PID_FILE`). Verify: new unit tests cover absent
  section (default), valid absolute value, and invalid values (relative path,
  wrong type) failing startup with the key named.
- [x] 1.2 Create the journal root `<data>/history` at server startup when
  absent, with a restrictive mode. Verify: unit test with a tmp data dir (and
  the env override) shows the directory created at startup with the expected
  mode; second startup with the directory present succeeds.
- [x] 1.3 Wire `MCP_GENTOO_DATA_DIR` into the integration and QEMU harness
  isolation so the journal lands in a test-local directory. Verify: the
  integration suite passes with the override pointing at a scratch path and no
  test run writes under `/var/lib/mcp-gentoo`.
- [x] 1.4 Document the `[paths]` section in `deployment/config.example.toml`:
  the key, the default, that the daemon creates and protects the directory,
  and the env override. Verify: manual review — the example matches the keys
  `config.py` parses and the comments state the protection and default.

## 2. Journal core

- [x] 2.1 Implement session storage: directory naming `YYYY.MM.DD_HH.MM.SS.mmm`
  with zero-padded local milliseconds, `session.json` carrying start and close
  times. Verify: unit tests (tmp dir, no Portage) show names sort
  lexicographically in chronological order, milliseconds are zero-padded, and
  `session.json` records the start.
- [x] 2.2 Implement the record writer: `tools_called.json` entries keyed by
  epoch-microsecond id assigned under the journal lock with a monotonic guard,
  each entry carrying tool, parameters, result (never capped), and `finished`;
  a deferred registration records `finished: false` with the immediate result.
  Verify: unit tests show two records within the same second carry distinct
  ids, the entry shape matches, and a deferred record starts unfinished.
- [x] 2.3 Implement in-place finalization of an unfinished record by id.
  Verify: unit test shows the first finalize sets `finished: true` with the
  final result and a second finalize changes nothing.
- [x] 2.4 Implement the comment writer: one `<id>.md` file per comment under
  the session directory, local-time header line and text below; empty text is
  refused with `invalid_comment`; comments are accepted for closed sessions.
  Verify: unit tests cover a new comment file's name and header, accumulation
  of two comments without touching the first, the empty-text refusal, and a
  comment into a closed session.
- [x] 2.5 Implement liveness and restart adoption: a session is active only
  when its directory is the most recent by name, carries no close time, and
  its newest file's mtime is within 24 hours; startup adopts the most recent
  qualifying session; a late comment never reactivates an older closed
  session. Verify: unit tests with controlled mtimes (`os.utime`) cover fresh
  active, 25-hour lapsed refusing, restart adoption, and a late comment into
  a closed session leaving it closed.

## 3. Session tools

- [x] 3.1 Implement the lifecycle tools in a new registry module
  (`session_history`): `start_session` returning the session id plus the
  canonical English instruction text from design decision 8; `close_session`
  marking the session closed and returning the call and comment counts,
  refusing `no_active_session` with none active; `list_sessions` paginating
  per query-conventions with id, local start time, state (active/closed/
  lapsed), and counts, marking the active session. Verify: unit tests cover
  each contract, `session_already_active` on a second start, and the summary
  counts after recorded work.
- [x] 3.2 Implement the reader tools: `get_session_record` (lifecycle state,
  call ids with tool names and local times, comment ids with times,
  `not_found` for unknown sessions); `get_session_meta` (the stored record
  uncapped, `not_found` for unknown ids); `get_session_comment` (whole,
  head, tail, and range modes matching the read tool's content conventions,
  `not_found` for unknown ids). Verify: unit tests cover every mode and the
  not-found paths.
- [x] 3.3 Register the module in `build_server`. Verify:
  `build_server(...).list_tools()` carries all seven session tools and
  `make check` passes.

## 4. Mutation gate and recording

- [x] 4.1 Implement the shared gate-and-record helper that gated handlers
  call: an entry check refusing `no_active_session` with a reason when no
  session is active; a success exit appending one journal entry with the full
  parameters and the result, never capped; a journal-write failure letting
  the mutation stand, reporting the missing audit record in the result, and
  logging a warning; deferred calls recording `finished: false` and handing
  their record id to the caller. Verify: unit tests against a fake mutation
  tool cover refusal-before-side-effect, success recording, the audit-gap path
  (result flag plus warning), and deferred recording.
- [x] 4.2 Wire the seven filesystem mutation tools (`create_path`, `edit_file`,
  `delete_path`, `rename_path`, `copy_path`, `chown_path`, `chmod_path`)
  through the helper — entry check in each handler, recording at the `_finish`
  success exit. Verify: a parameterized unit test shows each tool refusing
  `no_active_session` and mutating nothing with no session, and recording its
  full payload on success.
- [x] 4.3 Wire the remaining mutation tools through the helper (entry check
  plus recording at the success exit): `flag_on`, `flag_off`, `flag_rm`;
  `create_set`, `delete_set`, `add_to_set`, `remove_from_set`;
  `add_keywords`, `remove_keywords`; `mask_package`, `unmask_package`;
  `set_profile`; `set_toolchain_version`; and in `repositories`:
  `add_repository`, `add_repository_from_url`, `remove_repository`, with
  `sync_repository` recording deferred. Verify: the parameterized gate sweep
  covers every listed tool and shows `sync_repository` records
  `finished: false`.
- [x] 4.4 Adapt the existing unit test modules that call gated handlers
  directly — starting with `tests/unit/test_file_mutations.py`, then auditing
  the remaining gated-tool unit modules — with a per-test session fixture:
  `MCP_GENTOO_DATA_DIR` pointed at `tmp_path`, session opened on setup and
  closed on teardown. Verify: the adapted suites pass with the gate in
  effect, existing assertions unchanged, and the fixture's journal carries
  entries for the mutations under test.
- [x] 4.5 Adapt the integration mutation test modules with a shared session
  fixture in `tests/integration/conftest.py` (a session started against the
  isolated data directory before gated live calls, closed afterwards):
  `test_package_use_flags`, `test_package_sets`, `test_package_keywords`,
  `test_package_masks`, `test_profiles`, `test_repositories`,
  `test_toolchains`. Add explicit tests proving a gated live call without a
  session refuses `no_active_session` and changes nothing. Verify: the live
  suite passes and the refusal tests pass.
- [x] 4.6 Add integration coverage of the real flow: start a session, run real
  filesystem mutations on scratch paths, confirm the journal carries the
  records with full payloads, close and check the summary counts. Verify: the
  tests/integration suite passes with real tools (not fakes).

## 5. Data-directory protection

- [x] 5.1 Extend `path_protection.py` so the configured data directory joins
  the effective protected set: automatic, not removable through configuration,
  and following the configured value. Verify: unit tests show the data
  directory in the effective set with an empty `[protected_paths]`, that
  configured entries cannot remove it, and that repointing `[paths] data`
  moves the protection.
- [x] 5.2 Cover the protection scenarios end to end: a file-mutation tool
  targeting anything under the journal root refuses `protected_path` and
  writes nothing, reads/listing/search stay open, and session tools
  (`add_session_comment`) are unaffected. Verify: integration tests mirroring
  the four scenarios in the filesystem-protection delta pass.

## 6. Sync finalization

- [x] 6.1 Carry the originating session and record id from the deferred
  `sync_repository` registration through the sync tracker, and have
  `sync_status` finalize the record in place on first observation of a
  finished synchronization — success and failure alike — exactly once,
  targeting a closed session without reactivating it, leaving a daemon death
  before observation as `finished: false`. Verify: unit tests cover the
  tracker transitions and the once-only rule; an integration test in
  tests/integration runs a real synchronization and shows the journal record
  finalized with the per-repository result.

## 7. ADRs and docs

- [x] 7.1 Write `docs/adr/0021` recording the session audit journal: the gate
  and recording duty as one shared convention, one active session, liveness
  by directory name plus mtime (create time unavailable on the host), and the
  `finished`-means-concluded semantics with in-place finalization — with the
  rejected alternatives (per-call files, per-second batches, multiple
  concurrent sessions, separate completion entries). Verify: the ADR is
  numbered, short, and in English; `make doc` builds.
- [x] 7.2 Write `docs/adr/0022` recording the data-directory decision:
  `[paths] data` under `/var/lib/mcp-gentoo` as the daemon's persistent
  state, protected automatically from file-tool mutations for journal
  integrity, reads open, session tools exempt — with the rejected alternatives
  (config-only protection, no protection, a history-specific key). Verify:
  the ADR is numbered, short, and in English; `make doc` builds.
- [x] 7.3 Write `docs/session-history.md` and add it to the mkdocs nav: the
  journal layout, the session lifecycle and liveness, the seven tools, and a
  pointer to the deployment secrets note. Verify: `make doc` builds with
  `--strict`.
- [x] 7.4 Update `docs/deployment.md`: the `[paths]` configuration, the
  journal location and its automatic protection, and the secrets-exposure
  note (journal records carry file content, the exposure class matches debug
  logging). Verify: `make doc` builds with `--strict`.

## 8. Catalog and prompts

- [x] 8.1 Regenerate the README tools section between the `tools:start` and
  `tools:end` markers: a new History domain row in the regeneration map
  (module `session_history`, block, docs page) and the tools table with
  first-sentence summaries carried over verbatim. Verify: manual review that
  the section equals `build_server(...).list_tools()` and every module links
  to its docs page.
- [x] 8.2 Review and update `tests/prompts/`: Covers blocks and prompt text
  exercising the seven new tools and the changed mutation contract (the
  session precondition). Verify: `tests/unit/test_prompt_coverage.py` passes.

## 9. Final checks

- [x] 9.1 Run the full check. Verify: `make check` passes after every group
  above has landed.

## 10. Revision: session scope (per-task closure observed in first use)

- [x] 10.1 Rework the session-scope wording so one session spans the user's
  whole request and `close_session` comes only when that request is fully
  fulfilled: the `start_session` instruction text, the `start_session`,
  `close_session`, and `add_session_comment` docstrings, the
  `session_journal` module docstring, design decisions 1 and 8 (with the
  revision note), the spec delta, the proposal, `docs/session-history.md`,
  ADR 0021, the README summary of the changed first sentence, and the
  duty-test assertion. Verify: the unit suite passes, `make doc --strict`
  builds, and the README registry-equality check reports no drift.

## Workflow follow-up

- Archive the change once implementation is reviewed (`openspec-archive-change`);
  the lifecycle action `commit-and-push` commits the archived change and its
  synced specs and pushes the branch automatically.