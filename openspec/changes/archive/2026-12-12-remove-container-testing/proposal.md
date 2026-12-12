# Proposal

## Why

The container test tier (ADR 0011) and the QEMU VM tier (ADR 0014) were
declared alternative integration tiers, with ADR 0014 recording the decision
that "the container tier is removed in a follow-up change once this
environment is proven" — and the `add-qemu-testing` change lists exactly this
removal as its follow-up. The VM tier is now proven: the integration suite
passes unmodified inside the VM (113/113, cold and warm runs, archived
`add-qemu-testing` tasks 6.3/9.1–9.4), and it covers strictly more ground
(real kernel, systemd, compound storages) with the same isolation guarantee
(disposable overlay over an immutable golden image). Keeping both tiers means
maintaining two assemblies of the same environment — the container's is now
redundant.

## What Changes

- **BREAKING** (development workflow only, not server behavior): remove
  `tests/container/` (Dockerfile, docker-compose.yml, entrypoint.sh) and the
  container Makefile targets `test-integration`, `build_image`, `run_image`.
- Rewire the test entry points per the explicit decision: `make test` and
  `make check` run unit tests on the host only; `test-integration` is removed
  entirely (no wrapper); the integration suite runs exclusively through
  `make qemu_test`.
- Remove the Docker cleanup from `clean`/`clean_all` (project-scoped compose
  teardown, stage3 image removal, builder cache) — Docker leaves the project's
  test story entirely (verified: no Docker references anywhere else in
  `tools/`, `deployment/`, `docs/deployment.md`, `.gitignore`,
  `docs/logging.md`).
- Resolve ADR 0011 with a "superseded by ADR 0014" banner (file kept — the
  project keeps every ADR; 0013 is the precedent for a removal being
  documented, and 0011's "isolation fixtures go" rationale still explains why
  mutation tests write the real `/etc/portage/sets`).
- Update ADR 0014's consequences paragraph (no more "alternative tiers").
- Update docs that present the container as the integration environment:
  `README.md` (targets table, Docker-prerequisite paragraph, clean/clean_all
  descriptions), `docs/test-packages.md` (three container references plus the
  curation probe instruction — the docker probe becomes a VM probe),
  `docs/host-information.md` (the ADR 0011 reference for container
  semantics).
- Wording-only sweep of `tests/integration/` docstrings/comments (6 files)
  that name the container as the isolation boundary; assertions are unchanged
  (the suite already passes in the VM unmodified).

This change is **pure tooling and docs**: no spec-level behavior changes.
The `host-information` spec's containerized-server scenario describes product
behavior (the server reports its runtime environment), which is unchanged and
stays. No conventions are touched (logging, Portage access, packaging,
deployment, secrets).

Environment constraints, verified rather than assumed:

- The VM tier is proven green: `add-qemu-testing` task 6.3 (pytest 113/113,
  exit 0, no tolerances) and tasks 9.1–9.4 (cold run from scratch, warm
  double run, `make check` green).
- The integration suite is container-agnostic — verified by running it
  unmodified in the VM (ADR 0014 consequences); `test_host_info.py`'s
  absence assertions (lspci/lsusb/dmidecode/smartctl) hold in the VM too.
- Docker has no other footprint in the repository (grep-verified), so no
  fallback path needs preserving.

## Capabilities

### New Capabilities

None — pure tooling/docs change (`skip_specs: true`).

### Modified Capabilities

None — no requirement changes.

## Impact

- **Removed**: `tests/container/`; Makefile targets `test-integration`,
  `build_image`, `run_image`; `CONTAINER`/`CONTAINER_STATE` variables; the
  Docker blocks of `clean`/`clean_all`.
- **Modified**: `Makefile` (`test`, `check`, `clean`, `clean_all`, header
  comments, `.PHONY`), `docs/adr/0011` (banner), `docs/adr/0014`
  (consequences), `README.md`, `docs/test-packages.md`,
  `docs/host-information.md`, docstrings/comments in 6
  `tests/integration/` files.
- **Unchanged**: `tests/integration/` assertions, `tests/unit/`, `tests/qemu/`,
  `src/`, all specs.
- Local state: `trash/container/testing/` (portage tree, venv, uv cache) is
  removed by the next `make clean` like any scratch; the previously built
  `mcp-gentoo-testing` image and compose entities are not touched by the new
  `clean` and can be removed manually once (`docker rmi mcp-gentoo-testing`).