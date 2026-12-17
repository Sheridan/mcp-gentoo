# Tasks

## 1. `observed_at` on the package status tools

- [x] 1.1 Add `observed_at` — `timestamps.format_local(time.time())` — to every
  response path of `handle_install_status` (`idle`, `orphaned`, `running`,
  `completed`, `failed`, `cancelled`).
  Verification: `tests/unit/test_package_install.py` extended — every state's
  payload carries `observed_at` matching ISO-8601 with a UTC offset; the
  module's unit tests pass.
- [x] 1.2 Same for `handle_uninstall_status` in `package_uninstall.py`.
  Verification: `tests/unit/test_package_uninstall.py` — every state carries
  the field in the convention's format; tests pass.
- [x] 1.3 Same for `handle_depclean_status` in `package_depclean.py`.
  Verification: `tests/unit/test_package_depclean.py` — every state carries
  the field; tests pass.

## 2. `observed_at` on `sync_status` and `search_status`; normalize `search_status` timestamps

- [x] 2.1 Add `observed_at` to the `handle_sync_status` payload in
  `repositories.py`.
  Verification: `tests/unit/test_repositories.py` asserts the field on idle,
  running, and finished syncs; tests pass.
- [x] 2.2 Add `observed_at` to both `handle_search_status` branches (`ok`
  snapshot and `not_found`), and normalize the snapshot's `started_at` /
  `finished_at` from raw epoch floats to `timestamps.format_local` (`None`
  passes through as `None`); update the tool docstring's Returns section.
  Verification: `tests/unit/test_file_search.py` — timestamps assert as
  convention strings or `None` in both branches; existing float assertions
  updated; tests pass.

## 3. `history_hint` and the poll-loop recipes in the descriptions

- [x] 3.1 Add the `history_hint` field to the `running` payloads of real
  (non-pretend) runs of the three package status tools: `install_status`
  points at `package_install_history`, `uninstall_status` and `depclean_status`
  at `package_uninstall_history`; the text speaks of the interval's history as
  a whole, never of one package.
  Verification: unit tests assert the hint is present while a real run is
  `running` and absent from `idle`/`completed`/`failed`/`cancelled`/`orphaned`
  payloads and from pretend runs' `running` payloads; tests pass.
- [x] 3.2 Extend the three package status tools' docstrings (the SDK takes
  `__doc__` as the description) with the poll-loop recipe and caveats: window
  the history tools on the previous observation's `observed_at`; bootstrap the
  first call from `started_at`; the in-progress package may read `failed: true`
  until its completion line lands — the status tool is authoritative for the
  run state; the log is host-wide and its lines may lag slightly.
  Verification: manual review of the docstring text against design decision 3's
  recipe list; `make check` stays green.

## 4. Docs

- [x] 4.1 Document the convention in `docs/query-conventions.md`: status tools
  carry `observed_at`, the server's clock at the response moment, in every
  state.
- [x] 4.2 Update `docs/package-installation.md`, `docs/package-removal.md`, and
  `docs/package-depclean.md` "watching a run" sections with the poll loop:
  report the current state plus the interval history via the hint's tool, and
  the caveats (failed-while-in-progress, host-wide log, lag).
- [x] 4.3 Update `docs/filesystem-tools.md` for the normalized timestamps and
  the new `observed_at`.
  Verification: `make doc` builds; each changed page matches the shipped
  behavior on manual review.

## 5. Prompt review and final gate

- [x] 5.1 Review `tests/prompts/` — the response contracts changed while tool
  names stay: update the prompt text and `Covers:` blocks that exercise
  `install_status`, `uninstall_status`, `depclean_status`, `sync_status`, and
  `search_status` (at minimum `groups/package-installation.md`,
  `groups/package-removal.md`, `groups/package-depclean.md`,
  `groups/repositories.md`, `groups/file-search.md`, and `global.md` /
  `read-only.md` where they name these tools).
  Verification: `tests/unit/test_prompt_coverage.py` passes.
- [x] 5.2 Full gate. Verification: `make check` passes (ruff, mypy strict,
  unit and integration suites).