# Tasks

## 1. Remove the container test environment

- [x] 1.1 Delete `tests/container/` (Dockerfile, docker-compose.yml,
  entrypoint.sh). Verification: `git status` shows exactly those three files
  deleted and the directory is gone.
- [x] 1.2 Rewire the Makefile: drop the `CONTAINER`/`CONTAINER_STATE`
  variables and the `test-integration`, `build_image`, `run_image` targets;
  make `test` = `test-unit` only and `check` = `install lint typecheck
  test-unit doctor` (the explicit decision: integration runs exclusively via
  `make qemu_test`); remove the Docker blocks from `clean`/`clean_all`
  (compose teardown, stage3 image removal, builder cache) keeping the
  `rm -rf trash` / `.qemu` / `.venv` semantics; update the header comment,
  `.PHONY`, and the `sudo_run` help text (drop the ADR 0011 container
  reference). Verification: `make -n test` and `make -n check` print no
  docker or `test-integration` invocations, and
  `grep -in "docker\|container\|test-integration\|build_image\|run_image"
  Makefile` returns no matches.

## 2. Resolve the ADRs

- [x] 2.1 Mark `docs/adr/0011-container-test-isolation.md` as superseded by
  ADR 0014 with a short banner at the top (file kept — the project keeps every
  ADR, and the "isolation fixtures go" rationale still explains why mutation
  tests write the real `/etc/portage/sets`). Verification: the banner is the
  first thing under the title and names ADR 0014; `make doc` passes (strict).
- [x] 2.2 Update `docs/adr/0014-qemu-test-environment.md`: the consequences
  paragraph no longer describes "alternative tiers until the follow-up
  change" — the QEMU VM is the single integration tier and the container tier
  is removed. Verification: no "follow-up change" or "alternative tiers"
  wording remains in the file; `make doc` passes.

## 3. Update the docs

- [x] 3.1 Rewrite the testing sections of `README.md`: the targets table
  (remove `test-integration`/`build_image`/`run_image` rows; `make test` and
  `make check` describe unit-only; `clean`/`clean_all` lose their Docker
  wording), the Docker-prerequisite paragraph (integration now requires the
  QEMU environment — KVM, `.qemu/`), and the QEMU section as the primary
  integration environment. Verification: `grep -in "container\|docker"
  README.md` returns no stale test-environment references, and every target
  listed in the table exists in the Makefile.
- [x] 3.2 Update `docs/test-packages.md`: the three "test container (ADR
  0011)" references become the test VM (ADR 0014), and the curation probe
  instruction replaces the `docker compose run --rm testing` probe with the
  VM equivalent (probe inside the VM via `tests/qemu/ssh.sh` / a
  `make qemu_test` cycle — tree, world file, and vdb read are the guest's,
  never the host's); "re-check when the base image is bumped" becomes
  re-check when the golden image is recreated. Verification: the file has no
  container/docker references and `make doc` passes.
- [x] 3.3 Update `docs/host-information.md`: the sentence presenting the
  ADR 0011 container test environment as what exercises runtime-environment
  semantics is rewritten for the VM test environment (unit tests still cover
  the degraded/container-like paths). Verification: no stale ADR 0011 test
  reference remains and `make doc` passes.

## 4. Wording sweep of the integration suite

- [x] 4.1 Rewrite the docstrings/comments in `tests/integration/`
  (test_host_info.py, test_package_files.py, test_package_inspection.py,
  test_package_search.py, test_package_sets.py, test_repositories.py) that
  name the container as the test environment or isolation boundary: the
  boundary is now the disposable VM overlay over the immutable golden image
  (ADR 0014). Also fix the `test_repositories.py` docstring that names the
  removed `make test-integration` target (now `make qemu_test`). Assertions,
  fixtures, and test logic are unchanged — the suite already passes in the VM
  unmodified. Verification:
  `grep -in "container\|test-integration\|build_image\|run_image"
  tests/integration/*.py` returns only deliberate references to
  containerized-server product semantics (spec-level, e.g. the
  host-information runtime-environment requirement) or nothing at all;
  `make lint` passes.

## 5. Final verification

- [x] 5.1 `make check` passes with the new wiring (install, lint, typecheck,
  test-unit, doctor — no Docker, no container). Verification: exit 0.
- [x] 5.2 `make clean` works without the Docker blocks. Verification: exit
  0, `trash/` is emptied and recreated, `trash/container/` is gone, and
  `.qemu/` (durable VM state) is preserved.
- [x] 5.3 `make qemu_test` — the single integration tier — is green.
  Verification: exit 0, in-VM pytest exits 0 with the suite passing, and the
  report under `trash/qemu/logs/<ts>/` records the green run.

## Workflow follow-up

- After review, archive the change; the project lifecycle then commits and
  pushes the archived change and its docs automatically.