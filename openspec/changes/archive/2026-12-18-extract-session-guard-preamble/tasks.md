# Tasks

## 1. Gate machinery in `session_journal`

- [x] 1.1 Add the `session_gated` decorator and the `active_session()` accessor
  to `src/mcp_gentoo/session_journal.py` per design decisions 1–4: a
  `ContextVar` set by the wrapper with the token reset in `finally`; sync and
  async branches dispatched on `inspect.iscoroutinefunction`; ParamSpec
  overloads preserving the handler signature; `functools.wraps` on both
  wrappers; the wrapper refuses with `refusal()` before the body runs when no
  session is active; `active_session() -> str` returns the context-bound id
  and raises `RuntimeError` outside a gate. Verification: new tests in
  `tests/unit/test_session_journal.py` — sync handler refuses with the exact
  `refusal()` payload and its body never runs (tripwire); sync handler passes
  through with `active_session()` returning the started session; the same
  pair for an async handler; two sequential gated calls each observe their
  own session; `active_session()` outside a gate raises `RuntimeError`;
  `.venv/bin/pytest tests/unit/test_session_journal.py` green.
- [x] 1.2 Add the schema-and-dispatch preservation test: for a decorated
  sample handler, assert `inspect.signature`, `inspect.iscoroutinefunction`,
  `__name__`, and `__doc__` equal the undecorated original's — the SDK
  resolves input schemas through `inspect.signature`, which follows
  `__wrapped__` (design decision 3, first risk). Verification: the test in
  `tests/unit/test_session_journal.py` passes; `make check` is green with the
  new machinery in place and no handler converted yet.

## 2. Convert the gated handlers (36 sites, 16 modules)

Each conversion replaces the three-line guard with `@session_journal.session_gated`
on the handler and `session = session_journal.active_session()` in the body,
keeping the sync-guard and recording steps exactly where they are.

- [x] 2.1 Async cluster — `file_tools.py` (7 handlers: create/delete/rename/copy/
  edit/chown/chmod_path) and `package_source_extraction.py`
  (extract_package_source). Verification:
  `.venv/bin/pytest tests/unit/test_file_tools.py tests/unit/test_source_extraction.py`
  green; `tests/unit/test_mutation_gate.py` sweep green (the seven filesystem
  tools are driven for real); `grep -n "current_session()"` over both modules
  shows no remaining guard.
- [x] 2.2 Config and repository cluster — `config_updates.py` (2),
  `repositories.py` (4), `profiles.py` (1), `toolchains.py` (1). Verification:
  `.venv/bin/pytest tests/unit/test_config_updates.py tests/unit/test_repositories.py
  tests/unit/test_profiles.py tests/unit/test_toolchains.py` green; sweep green;
  `grep -n "current_session()"` over the four modules shows no remaining guard.
- [x] 2.3 USE-flags, sets, keywords, masks, licenses — `package_use_flags.py` (3),
  `package_sets.py` (4), `package_keywords.py` (2), `package_masks.py` (2); and
  per design decision 5, move `_write_license`'s gate onto its four handlers
  (decorator on each, helper keeps the sync guard and pipeline, helper
  docstring names the decorator as the gate's owner). Verification:
  `.venv/bin/pytest tests/unit/test_use_flags.py tests/unit/test_package_sets.py
  tests/unit/test_package_keywords.py tests/unit/test_package_masks.py
  tests/unit/test_package_licenses.py` green; sweep green (license and set tools
  included); `grep -n "current_session()"` over the five modules shows no
  remaining guard.
- [x] 2.4 Runs, news, depclean, env, session tools — `news.py` (2),
  `package_depclean.py` (2), `package_env.py` (2), `package_install.py`
  (cancel_install only — `handle_install_packages`, `_start`, and `_prelaunch`
  stay untouched), `session_history.py` (close_session only —
  `handle_start_session` stays untouched). Verification:
  `.venv/bin/pytest tests/unit/test_news.py tests/unit/test_package_depclean.py
  tests/unit/test_package_env.py tests/unit/test_package_install.py
  tests/unit/test_session_history.py` green; sweep green; `grep` over the five
  modules shows only the documented survivors.
- [x] 2.5 Document the inline survivors and touch the sweep's contract wording:
  comments on `package_install._prelaunch`, the two `package_uninstall.py`
  handlers (gate follows argument validation — hoisting it would flip which
  refusal wins), and `session_history.handle_start_session` (inverted guard),
  each naming `@session_gated` as the standard form and the reason this site
  does not use it (design decision 6); update the `tests/unit/test_mutation_gate.py`
  docstring so the tripwire property reads true of the wrapper (the gate is the
  wrapper's first act). Verification: comments present on review;
  `.venv/bin/pytest tests/unit/test_mutation_gate.py` green.

## 3. Integration verification

- [x] 3.1 Full `make check` green: lint, mypy strict, unit tests, doctor.
  Expected outcome: zero errors; the mutation-gate sweep passes with every tool
  gated through the decorator or a documented inline form.
- [x] 3.2 `make qemu_test` green — the runtime dispatch path is touched (the
  wrapper now sits in front of every converted handler; precedent: issue #1).
  Expected outcome: the QEMU integration tier passes.

## Workflow follow-up

- Archive the change through the openspec archive workflow after the operator
  review; the archive lifecycle's commit-and-push must carry the `Refs #14`
  trailer (github-issue skill), never a closing keyword.
- After the push succeeds, re-check the issue state and close issue #14 with
  the verification summary (`gh issue close 14 --comment ...`).