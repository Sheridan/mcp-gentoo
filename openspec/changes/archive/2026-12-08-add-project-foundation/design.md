# Design

## Context

See `proposal.md` — Why. The repository is empty apart from `LICENSE`, `README.md`, and `openspec/`.

Constraints that shape the approach, verified against the target host rather than assumed:

- Host is Gentoo 2.18 with Portage 3.0.83, Python 3.14.10, uv 0.13.5.
- The `portage` Python package is installed in system site-packages for **3.12, 3.13, and 3.14**.
- `uv venv` without `--system-site-packages` cannot import `portage` at all.
- `portage==3.0.83` *is* published on PyPI, but a venv-installed copy resolves its data paths into the venv
  (`PORTAGE_BASE_PATH` → `.venv/lib/portage`, `GLOBAL_CONFIG_PATH` → `/share/portage/config`). Both are wrong.
- `portage` ships no type information, which collides directly with a mypy-strict requirement.
- The official `mcp` SDK at 2.3.0 requires Python >= 3.11 and pins `mcp-types==2.3.0` exactly.
- Portage 3.x reorganized its Python API: `portage.repo` and `portage.portdb` no longer exist at the top level.
  The current surface is `portage.repository`, `portage.dbapi.portdb`, `portage.package`, `portage._sets`,
  `portage.sync`, `portage.dep`, `portage.util`. Published tutorials mostly predate this.

## Goals / Non-Goals

**Goals:**

- A working toolchain where `make install && make lint && make test-unit` succeeds from a clean clone.
- One sanctioned place to look up any base operation: the Makefile.
- Conventions written down where an agent will actually read them (`AGENTS.md`, `openspec/config.yaml`, ADRs),
  not scattered across prose.
- A typed boundary that keeps the untyped Portage library from leaking into the codebase.
- A preflight check that fails fast when the environment cannot support the project.

**Non-Goals:**

- No MCP server, no tools, no package-management logic. Behavior arrives in `mcp-server-base` and later.
- No systemd unit, no deployment automation. Those belong to the authorization/deployment work.
- No CI pipeline. Noted as an open question; the Gentoo requirement makes it non-trivial.
- No package publishing to PyPI beyond what `make release` would eventually drive.

## Decisions

### 1. uv + `pyproject.toml` as the single center

`pyproject.toml` following PEP 621 holds project metadata and dependencies; `[tool.uv]`, `[tool.ruff]`, and
`[tool.mypy]` hold tool configuration. `uv.lock` is committed for reproducibility.

*Alternatives considered:* **poetry** — heavier, and its own lock/build model diverges from PEP 621 tooling.
**pdm** — perfectly PEP-correct and a reasonable choice, but slower and less common in this ecosystem; uv is
already installed and is the fastest of the three. **requirements.txt / setup.py** — explicitly excluded by the
conventions; they duplicate state that `pyproject.toml` already owns.

### 2. Portage comes from system site-packages, never from PyPI

The venv is created with `--system-site-packages`, and the Makefile's install target owns that flag so no
contributor has to remember it.

*Evidence:* with the flag, `PORTAGE_BASE_PATH` resolves to `/usr/lib/portage`, `PORTAGE_BIN_PATH` to
`/usr/lib/portage/python3.14`, and `GLOBAL_CONFIG_PATH` to `/usr/share/portage/config` — all present. Without
it, `import portage` raises `ModuleNotFoundError`; with a PyPI-installed copy, the paths point inside the venv
where the data does not exist.

*Alternatives considered:* **PyPI `portage`** — rejected on the evidence above; it would require overriding
`PORTAGE_BASE_PATH` and every other path constant by hand, and it drifts from the system Portage on upgrade.
**Runtime `sys.path` bootstrap** pointing at `/usr/lib/python3.X/site-packages` — rejected as fragile,
version-specific, and invisible to mypy.

*Consequence:* the project only runs on Gentoo. This is accepted deliberately and must be stated in the README.

*Scope of the constraint:* this is a **development-venv** problem only. When the package is installed by
`emerge`, it lands in `/usr/lib/python3.X/site-packages/` — the same tree that already holds the system
`portage` — so `import portage` resolves natively and no site-packages flag is involved. Nothing about this
constraint belongs in the ebuild, and carrying it into the packaging path would be a mistake.

### 3. A typed facade isolates Portage

All Portage access goes through a thin adapter layer under `src/` that is fully type-annotated. The untyped
`portage` package is imported only inside that layer, and mypy is configured to ignore missing imports for
`portage.*`.

This is not decoration — it is what makes mypy strict survivable. Without the boundary, every call site would
need `# type: ignore`, and strict mode would have to be weakened globally.

*Alternatives considered:* **global `disallow_untyped_calls = false`** — rejected; it disables the check
everywhere to accommodate one untyped dependency. **Writing stubs for portage** — rejected as disproportionate
maintenance against an internal, moving API.

### 4. Python floor: `>=3.12`

`mcp` 2.x needs >= 3.11. System Portage exists for 3.12, 3.13, and 3.14. Choosing 3.12 as the floor keeps the
venv able to find a matching `portage` in system site-packages across Portage upgrades, rather than pinning to
the single newest interpreter.

A preflight check in `tools/` verifies that the venv interpreter can import `portage` and that the resolved
Portage paths exist, and fails with an actionable message otherwise. This converts the biggest environment
failure mode into a clear error at `make install` time instead of a confusing crash at runtime.

### 5. ruff replaces black, isort, and flake8 — with `T20` enforced in `src/` and `tests/`

One tool for linting and formatting. `flake8-print` (`T20`) is enabled so `print()` cannot pass the linter in
`src/` and `tests/`. `tools/` is exempt via `per-file-ignores`, because those are CLI helpers whose whole job is
writing to stdout; the daemon is not.

*Why not leave `tools/` strict too:* the exemption is deliberate and narrow. Granting it broadly would gut the
rule in the one place it matters.

### 6. `T20` is necessary but not sufficient — add an audit test

`print()` is caught by ruff. `logging.StreamHandler(sys.stdout)` is not, and it breaks the same contract.

Mitigation, in order of strength:

- All logging setup lives in exactly one module, so there is one place to audit.
- A test asserts that no handler writing to stdout is configured on the root logger.
- The logging level is read from the environment, never hardcoded.

### 7. Makefile as the single entry point

The Makefile is a thin wrapper over `uv` and `ruff`, containing no build logic of its own. Targets: `install`,
`lint`, `format`, `typecheck`, `test`, `test-unit`, `test-integration`, `doc`, `clean`, `release`, `check`.

*Alternative considered:* documenting raw `uv` commands in the README. Rejected — the conventions require a
Makefile, and it gives `make` as the discoverable vocabulary for both humans and agents.

### 8. `trash/` as the sanctioned scratch directory

`trash/` holds temporary files and is gitignored. `trash/opencode/` is reserved for agent scratch space —
intermediate logs, throwaway scripts. `make clean` empties it.

The value is not tidiness; it is that there is now a directory that is *definitely* not committed, which removes
a whole class of accidental-secret and accidental-artifact mistakes.

Tool caches live here too. Ruff, mypy, and pytest are configured (in `pyproject.toml`) to write
`.ruff_cache`, `.mypy_cache`, and `.pytest_cache` under `trash/`, so `make clean` sweeps them away with the
rest of the regenerable junk. `.venv` deliberately stays at the project root: `make clean` empties `trash/`,
and a venv deleted there would be recreated by uv on next use *without* `--system-site-packages` — silently
losing the system `portage` import (decision 2), which is exactly the failure mode `make doctor` exists to
surface.

### 9. `deployment/` holds deployment artifacts; deploying is not this project's job

The project does not deploy itself. What it ships, under `deployment/`, is what an administrator needs in order
to deploy on Gentoo:

- `deployment/gentoo/` — the Gentoo packaging. `mcp-gentoo-9999.ebuild` tracks the repository as a live
  ebuild; `mcp-gentoo-<version>.ebuild` is produced for each release. Supporting files the ebuild installs —
  the systemd unit, example configuration — live in that directory's `files/` subdirectory, which is the
  conventional location for an ebuild's file installs.
- `deployment/<tool>/` — configuration for any other deployment tool an administrator may choose, one
  subdirectory per tool.

The distinction that matters is authorship versus execution. The project produces correct, current artifacts
and states their constraints; it does not decide how or whether an administrator deploys, and it does not ship
automation that mutates a host.

**On reverse proxies:** whether to put nginx in front is the administrator's decision. The project's job is to
make that decision easy, not to forbid it. The constraint that must be documented rather than hidden is that a
proxy serving a real hostname requires the transport security settings to name that hostname explicitly — the
localhost-only default refuses the request otherwise, with a `421` whose reason appears only in the server
log. Shipping a configuration that preserves the `Host` header, alongside a note explaining the hostname
requirement, is the helpful form. Hiding the requirement is not.

*Alternatives considered:* **refusing to ship proxy configuration at all** — rejected; it leaves the
administrator to rediscover a `421` whose cause is invisible client-side. **Shipping a deployment automation
script** — rejected; deploying is explicitly not this project's job.

### 10. Secrets live outside the repository

The mechanism is not `.gitignore` — it is that secrets are never in the tree to begin with. In production the
credential lives in `/etc/portage/mcp-gentoo.toml`, a file the administrator creates outside the repository.
The repository ships `deployment/config.example.toml`, which documents every key and carries an obviously
non-secret placeholder. `.gitignore` is defense in depth, not the control.

The development configuration is deliberately not a secret store. `make run` reads the committed example as
is, because on loopback on a developer machine a placeholder credential protects nothing that an attacker
could not already read. The guard against the example reaching production is structural: the deployed service
reads a different path and fails to start when it is absent.

### 11. Configuration lives in one TOML file, in two known locations

Development reads `deployment/config.example.toml`. Production reads `/etc/portage/mcp-gentoo.toml`. The same
keys, the same shape, the same loader.

`/etc/portage/` is chosen because it is where a Gentoo administrator already looks for package-manager
configuration, and because the ebuild that installs this service will be maintained alongside Portage tooling.
The trade-off is that the directory is not owned by this project, so the service must tolerate it being
populated by other means.

There is no environment-variable channel for configuration and no `EnvironmentFile=`. One file, one source.
The credential is a key in that file rather than a separate secret, which removes any possibility of the unit
file and the configuration disagreeing.

### 12. ADRs are short, numbered, English, and agent-maintained

`docs/adr/NNNN-kebab-title.md`. Short by construction — a decision that needs a essay is either two decisions
or not a decision. Agents are expected to read existing ADRs before proposing a contradicting choice, and to
add one when they make a load-bearing decision.

*Alternative considered:* full MADLAD / Nygard templates. Rejected as too heavy for a project this size; the
user asked for short records.

### 13. Preferring the Portage Python API for reads and the `emerge` subprocess for writes

This amends the project's stated preference for direct Portage library calls. The preference stands, but it is
a preference rather than a hard requirement, because for write operations the library surface does not exist.

What was verified against Portage 3.0.83 on the target host:

- `portage.package.ebuild` provides `doebuild`, `fetch`, `getmaskingstatus`, `getmaskingreason`,
  `profile_iuse`, `digestcheck`, and `prepare_build_dirs` — but **no `emerge.py` and no `merge.py`**. The
  orchestration that resolves dependencies and performs a merge is not in that namespace.
- The actual merge entry point is `_emerge.main.emerge_main`, a **private top-level module** outside the
  `portage` package namespace. The `emerge` command itself is a thin wrapper that imports it.
- Read-side APIs do exist and are usable: `portage.dbapi.vartree`, `portage.dbapi.porttree`,
  `portage.dbapi.bintree`, and `portage.repository.config`.

The resulting guidance:

| Operation class | Approach |
|---|---|
| search, package info, installed list | Portage Python API |
| repository configuration, masking status | Portage Python API |
| install, remove, sync | `emerge` subprocess |

Reaching into `_emerge` would tie the project to a private, underscore-prefixed module that carries no
stability guarantee and moves between Portage releases. The subprocess boundary is the supported interface.

This is recorded as a preference, not a rule. A future operation may justify a different boundary, and that
decision should then be recorded as its own ADR rather than silently deviating.

### 14. Portage 3.x reorganized its Python API

`portage.repo` and `portage.portdb` no longer exist at the top level. The current surface is
`portage.repository`, `portage.dbapi.portdb`, `portage.package`, `portage._sets`, `portage.sync`,
`portage.dep`, and `portage.util`.

Most published tutorials, blog posts, and examples predate this and must not be followed. Code written against
the old names will not import.

### 15. Docs: Markdown, English, partly generated from code

Hand-written documentation lives in `docs/` as Markdown. The API reference is generated from docstrings.

Tool: **mkdocs + mkdocstrings-python**, confirmed. It keeps hand-written docs as Markdown (a stated convention)
while generating API pages from the same docstrings, and it folds into the existing `make doc` target.

*Alternatives considered:* **Sphinx + autodoc** — more powerful, but reST-centric and heavier than this project
needs; it would push hand-written docs away from Markdown. **pdoc** — minimal, but emits a standalone site that
does not sit beside hand-written Markdown, giving two artifacts instead of one.

## Risks / Trade-offs

- **[Risk] `--system-site-packages` makes the venv non-hermetic.** The build is no longer reproducible from a
  lockfile alone; it depends on what the host has installed.
  → *Mitigation:* the preflight check in `tools/` fails fast with an actionable message; the README states the
  Gentoo-only requirement outright; `make doctor`-style verification is part of `make check`.

- **[Risk] Portage's Python API is internal and moves between releases.** Code written against it can break on a
  routine `emerge -u sys-apps/portage`.
  → *Mitigation:* the typed facade confines the damage to one layer; integration tests exercise real Portage so
  breakage surfaces in CI or a manual run rather than in production; an ADR records that published examples are
  stale so nobody codes from them.

- **[Risk] mypy strict is weakened by the `portage.*` override.**
  → *Mitigation:* the override is scoped to `portage.*` only, and the facade layer is fully typed, so the
  weakening is bounded to the boundary rather than spread through the codebase.

- **[Risk] `T20` gives false confidence about stdout discipline.**
  → *Mitigation:* decision 6 — single logging module plus an audit test.

- **[Risk] A developer on a non-Gentoo machine cannot run anything.**
  → *Mitigation:* accepted. Unit tests are written to not require Portage, which is exactly why the
  `tests/unit` / `tests/integration` split exists.

- **[Trade-off] The Makefile adds an indirection layer over `uv`.** Accepted for discoverability and because the
  conventions require it. Kept logic-free so it cannot rot into a build system.

- **[Trade-off] `tools/` is exempt from `T20`.** A small, deliberate hole. The alternative is either disabling
  the rule or writing dev scripts that log to stderr for no benefit.

## Migration Plan

Nothing is deployed, so there is no rollback beyond deleting files.

1. Create `pyproject.toml` with PEP 621 metadata and the `[tool.uv]`, `[tool.ruff]`, `[tool.mypy]` sections.
2. Create the directory skeleton, including `trash/opencode/`, and `.gitignore`.
3. Add the Makefile wrapping `uv` and `ruff`.
4. Add the preflight check to `tools/` and wire it into `make install` and `make check`.
5. Add `AGENTS.md` and populate `openspec/config.yaml` with the project context and per-artifact rules.
6. Write the ADRs listed above into `docs/adr/`.
7. Verify from a clean state: `make install`, `make lint`, `make typecheck`, `make test-unit`.
8. Commit. Message in English.

## Open Questions

- **CI scope.** A CI pipeline would need a Gentoo container to satisfy the Portage requirement, which is real
  work. Deferred out of this change; it may be worth its own change once the test split is proven.
  *Review at archive (2026-12-08):* stays deferred — the test split is proven (unit tests run without Portage;
  the integration target tolerates an empty suite). Revisit when real integration tests land.
- **Exact Python floor.** `>=3.12` is reasoned from the installed Portage site-packages and is a one-line edit
  later if a different interpreter proves necessary. It does not change the approach or the task breakdown.
  *Review at archive (2026-12-08):* confirmed — the venv on Python 3.14.10 resolves the system `portage`
  correctly, and system site-packages exist for 3.12–3.14. The floor stays `>=3.12`.