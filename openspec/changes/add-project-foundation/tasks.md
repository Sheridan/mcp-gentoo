# Tasks

## 1. Packaging and toolchain

- [x] 1.1 Create `pyproject.toml` with PEP 621 metadata, runtime dependency `mcp>=2.3,<3`, and dev
  dependencies `ruff`, `mypy`, `pytest`, `mkdocs`, `mkdocstrings-python`. Verify: `uv sync` completes and
  creates `.venv`.
- [x] 1.2 Configure `[tool.ruff]` in `pyproject.toml`: target Python version, line length, `T20` enabled for
  `src/` and `tests/`, and a `per-file-ignores` exemption for `tools/`. Verify: `make lint` passes on a clean
  tree, and a deliberately added `print()` in `src/` is rejected by the linter.
- [x] 1.3 Configure `[tool.mypy]` in strict mode with an `ignore_missing_imports` override scoped to
  `portage.*` only. Verify: `make typecheck` passes, and a deliberately unannotated function in `src/` is
  rejected.
- [x] 1.4 Create the `src/mcp_gentoo/` package with `__init__.py` exposing `__version__`. Verify: the package
  imports in the venv and `make typecheck` still passes.
- [x] 1.5 Commit `uv.lock`. Verify: a clean `uv sync` from the lockfile reproduces the environment.
- [x] 1.6 Configure tool caches to live under `trash/`: ruff `cache-dir`, mypy `cache_dir`, and pytest
  `cache_dir`, all pointing at `trash/`. Verify: after `make lint`, `make typecheck`, and `make test-unit`,
  no `.ruff_cache`, `.mypy_cache`, or `.pytest_cache` exists at the project root.

## 2. Repository hygiene

- [x] 2.1 Add `.gitignore` covering `.venv/`, `trash/`, `__pycache__/`, build artifacts, and local secret files.
  Verify: `git status` shows none of these after creating them.
- [x] 2.2 Create the directory skeleton: `trash/opencode/` and `deployment/gentoo/files/`, each with a
  `.gitkeep` so the directories exist. Keep `trash/` contents ignored but commit `deployment/`. Verify:
  `git check-ignore trash/opencode/x` matches while `deployment/gentoo/files/.gitkeep` is tracked.
- [x] 2.3 Document the `deployment/` convention in `docs/`: the project ships deployment artifacts but does not
  deploy; `deployment/gentoo/` holds the ebuilds and the files they install; `deployment/<tool>/` holds
  configuration for any other tool an administrator chooses. Verify: the page states that a proxy serving a
  real hostname must name it in the transport security settings, rather than implying the default works.
- [x] 2.4 Create `deployment/config.example.toml` documenting every configuration key with development values
  and an obviously non-secret placeholder credential. Verify: `git grep` for likely secret patterns returns
  nothing but the placeholder, and the file is tracked.

## 3. Environment preflight

- [x] 3.1 Implement `tools/check_env.py`, which verifies that the current interpreter can import `portage`,
  that `PORTAGE_BASE_PATH` and `PORTAGE_BIN_PATH` resolve to real directories outside the venv, and that
  `GLOBAL_CONFIG_PATH` exists. Verify: it exits non-zero with an actionable message when run in a plain
  `uv venv` (no `--system-site-packages`), and exits zero on this host.
- [x] 3.2 Add unit tests for the path-resolution and reporting logic in `tests/unit/`, with the Portage
  import stubbed so the tests do not require Gentoo. Verify: `make test-unit` passes on a non-Gentoo machine.
- [x] 3.3 Add a `make doctor` target that runs `tools/check_env.py`, and wire it into `make check`. Verify:
  `make doctor` passes on this host and `make check` invokes it.
- [x] 3.4 State the Gentoo-only requirement and the `--system-site-packages` constraint in `README.md`.
  Verify: the README explains why a plain venv cannot run the project.

## 4. Logging foundation

- [x] 4.1 Implement `src/mcp_gentoo/logging_setup.py` configuring a single stderr handler with the level read
  from an environment variable, and no handler on stdout. Verify: `make typecheck` passes and the module is the
  only place in `src/` that configures logging.
- [x] 4.2 Add an audit test in `tests/unit/` asserting that the root logger has no handler writing to stdout,
  and that injecting one makes the test fail. Verify: `make test-unit` passes, and temporarily adding a stdout
  handler turns it red.
- [x] 4.3 Document the logging convention — stderr only, level from environment, single setup module — in
  `docs/`. Verify: `make doc` builds and the page is reachable from the docs index.

## 5. Makefile

- [x] 5.1 Create the `Makefile` wrapping `uv` and `ruff` with no build logic of its own: `install`, `lint`,
  `format`, `typecheck`, `test`, `test-unit`, `test-integration`, `doc`, `clean`, `check`, `doctor`. It holds
  only development operations; nothing in it deploys or mutates the host. Verify: every target runs
  successfully from a clean checkout.
- [x] 5.2 Implement `clean` to empty `trash/` without touching anything else. Verify: after `make clean`,
  `trash/` is empty and the source tree is unchanged. In particular, `clean` must not remove project-root
  dotfiles, since a development credential will live there later.
- [x] 5.3 Add a `release` placeholder that fails with a clear message until the release process is defined.
  Verify: `make release` exits non-zero with an actionable message rather than silently succeeding.
- [x] 5.4 Add a `run` placeholder that fails with a clear message until the server exists. Verify:
  `make run` exits non-zero with an actionable message; the target itself lands with `mcp-server-base`.

## 6. Conventions, ADRs, and documentation site

- [x] 6.1 Write `AGENTS.md` as a minimal pointer to the conventions rather than a restatement of them. Verify:
  it names where each rule lives instead of duplicating it.
- [x] 6.2 Populate `openspec/config.yaml` with the project `context` and per-artifact `rules` covering the
  agreed conventions. Verify: `openspec` loads the configuration without error.
- [x] 6.3 Write the ADRs into `docs/adr/`: Portage via system site-packages, stderr-only logging, typed Portage
  facade, ruff with `T20`, and MCP SDK 2.x. Verify: each file is short, numbered, and in English, and
  `make doc` renders them.
- [x] 6.4 Configure `mkdocs.yml` with `mkdocstrings-python` and an `mkdocs serve`-compatible nav. Verify:
  `make doc` builds the site and the generated API reference appears for `mcp_gentoo`.
- [x] 6.5 Add `docs/index.md` describing the project, the Gentoo-only constraint, and how to run the checks.
  Verify: the built site links from the index to every other docs page.

## Workflow follow-up

- Review the two open questions in `design.md` (CI scope, exact Python floor) before archiving.
- Archive the change once `make check` passes and the conventions are in place.
- Verify the archived result with `openspec list --specs` and `openspec show`.