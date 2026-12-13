# Tasks

## 1. Boundary, ADR, and the driver registry

- [x] 1.1 Write `docs/adr/0016-toolchain-orchestration-subprocess.md`:
  toolchain activation runs the toolchain's own management tool
  (`gcc-config` / `binutils-config` / `eselect <module> set`) as a subprocess
  under a fixed command form with a validated target — the project's first
  write boundary that is neither a direct file edit (ADR 0009/0010/0015) nor
  `emerge` (ADR 0003), exercising the boundary ADR 0003 reserved. Record the
  evidence (the active gcc is `gcc-config`'s state in `/etc/env.d/gcc/`, with
  no Portage API) and the rejected alternatives (reimplement per tool,
  read-only, route everything through eselect) from design decision 1. Add the
  ADR to the `mkdocs.yml` nav after 0015. Verify: `make doc` builds strict and
  lists ADR 0016.
- [x] 1.2 Create the driver registry in `src/mcp_gentoo/toolchains.py`: a
  curated per-toolchain entry — identity, management command form
  (`gcc-config`/`binutils-config`/`eselect`), where its installed versions and
  active pointer are read from, and the packages providing the management
  module and the toolchain — plus runtime presence probing (is the management
  module file present? are any versions present?). The registry declares
  support, never installation. The module imports no `portage`. Unit-test the
  registry shape and the presence probe with fake state rows — no Gentoo or
  Portage. Verify: the new unit tests pass; `uv run mypy` clean on the module;
  `uv run pytest tests/unit/test_portage_boundary.py` passes (no new importer).

## 2. The read side — `list_toolchains`

- [x] 2.1 Implement the state readers and assembly in `toolchains.py`: for each
  supported toolchain read its installed versions and active version from its
  state location (gcc: the `/etc/env.d/gcc/*` entries and the `config-*`
  pointer), probe availability, and assemble gap suggestions naming the missing
  module's package per the `host-information` convention — an unavailable
  toolchain never fails the whole call, and absence is a status distinct from
  failure. Unit-test the pure assembly with fake state — no Gentoo. Verify: the
  new unit tests pass; `uv run mypy` clean.
- [x] 2.2 Integration test for the read side in
  `tests/integration/test_toolchains.py`: on the target host `list_toolchains`
  reports gcc with its installed versions and the active one marked, read from
  `/etc/env.d/gcc/`; a toolchain whose management module is absent is reported
  unavailable with its package suggestion while the others report normally; a
  managed toolchain with no installed versions reports an empty list and is not
  an error. Verify: `uv run pytest tests/integration/test_toolchains.py` passes
  on the target host.

## 3. The write side — `set_toolchain_version`

- [x] 3.1 Implement activation in `toolchains.py`: validate the toolchain
  against the registry and the version against that toolchain's installed
  versions; run the management tool under the registry's fixed command form
  with the validated target, under a timeout, with no shell and no
  caller-supplied command string; confirm the outcome by exit status plus a
  state re-read, never by parsing human-oriented output; refuse an unknown
  toolchain or an uninstalled version with a reason, changing nothing.
  Unit-test validation, command-form construction, and the refusal paths with a
  faked subprocess and state. Verify: the new unit tests pass; `uv run mypy`
  clean.
- [x] 3.2 Integration test for the write side in
  `tests/integration/test_toolchains.py`: the refusal paths on the target host
  (an unknown toolchain, a version that is not installed) are each refused with
  a reason and leave the active version unchanged; the happy path activates an
  installed version, and the active pointer and a subsequent `list_toolchains`
  reflect it — run with an immediate revert, or in the QEMU VM if switching the
  test host's compiler is undesirable. Verify:
  `uv run pytest tests/integration/test_toolchains.py` passes on the target
  host.

## 4. The tools and docs

- [x] 4.1 Create the handlers and `register()` in `toolchains.py`:
  `list_toolchains` and `set_toolchain_version` over the module's core,
  `TOOL_NAMES`, and statuses carrying reasons; the listing is bounded (the
  supported toolchains are finite), so it carries no pagination. Unit-test the
  handler assembly with the core faked. Verify: the new unit tests pass;
  `uv run mypy` clean on the module.
- [x] 4.2 Register the tools in `server.py`: `toolchains.register(server)` and
  the module docstring's tool inventory. Verify: `make check` passes (install,
  lint, typecheck, unit tests, doctor).
- [x] 4.3 Write `docs/toolchains.md` — the two tools: their parameters,
  response shapes, and statuses; the availability/gap model and install
  suggestions; the ADR 0016 activation boundary. Add the page to the
  `mkdocs.yml` nav. Verify: `make doc` builds strict and lists the page.

## 5. Prompts

- [x] 5.1 Review and update `tests/prompts/`: add `groups/toolchains.md` (the
  existing group format) whose `Covers:` block names both tools, with prompt
  text exercising listing and activation; add `list_toolchains` to
  `read-only.md`'s `Covers:` list — it is legal in a read-only run — and keep
  `set_toolchain_version` out of it. Verify:
  `uv run pytest tests/unit/test_prompt_coverage.py` — no stale names, no gaps.

## 6. Final verification

- [x] 6.1 Run the full gates: `make check` and `make qemu_test`. Verify: both
  exit 0 with the toolchain unit, integration, prompt-coverage, and
  boundary-audit tests all passing.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- Verify the archived result: the `toolchains` spec lands under
  `openspec/specs/`, ADR 0016 is present, and `docs/toolchains.md` is in the
  nav.