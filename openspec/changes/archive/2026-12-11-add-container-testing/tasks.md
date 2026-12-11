# Tasks

## 1. Record the decision

- [x] 1.1 Write `docs/adr/0011-container-test-isolation.md` covering: the
  container as the isolation boundary; pinned `gentoo/stage3` date tag;
  first-run assembly (tree via `emerge-webrsync`, venv via uv, git via
  emerge-binpkg); limits via `cpuset: "0-1"` + `mem_limit: 4g` with the
  host's `--cpus` anomaly recorded as evidence (kernel 6.18.52-gentoo, runc
  1.4.3, systemd 261, Docker 29.9.0 — `cpu.max` missing from the container
  scope); the `clean`/`clean_all` contract including project-scoped-only
  Docker removal and the deliberate `.venv` deletion exception. Add the ADR
  to the `mkdocs.yml` nav. Verify: `make doc` builds `--strict` with the new
  ADR in the site, and design.md's references resolve to it.

## 2. Container definition under tests/container/

- [x] 2.1 Create `tests/container/docker-compose.yml` (project name
  `mcp-gentoo-testing`; `testing` service on bridge networking and `server`
  service with `network_mode: host`; both with `cpuset: "0-1"` and
  `mem_limit: 4g`; project source bind-mounted read-only; bind mounts
  `trash/container/testing/portage-tree` → `/var/db/repos/gentoo`, plus venv
  and uv-cache dirs under `trash/container/testing/`; `server` mounts
  `deployment/config.example.toml` as-is) and a minimal `Dockerfile`
  (`FROM gentoo/stage3:<pinned date tag>`). Verify:
  `docker compose -f tests/container/docker-compose.yml config` renders both
  services with the limits, and `docker compose build` succeeds producing a
  project-scoped image name.
- [x] 2.2 Extend the `Dockerfile`: install pinned `uv` (matching the host at
  implementation time) straight from a PyPI wheel — fetch the manylinux
  x86_64 wheel via the PyPI JSON API and unpack the self-contained binary.
  No pip bootstrap: stage3's python is PEP 668 externally managed and
  ensurepip's install refuses (discovered during implementation; the spike's
  `ensurepip --version` probe never exercised the install). Never the uv
  project's install-script host (unreachable from containers on this network,
  verified in the spike); set the entrypoint script. Verify: `docker compose
  build` succeeds and `docker run --rm --entrypoint uv <image> --version`
  prints the pinned version; the Dockerfile contains no astral.sh reference.
- [x] 2.3 Write `tests/container/entrypoint.sh`: idempotent checks guarded by
  marker files in the persistent mount — (1) tree missing →
  `emerge-webrsync`; (2) `uv sync` with `UV_PROJECT_ENVIRONMENT` pointing at
  the mount-resident venv, `UV_CACHE_DIR` in the mount, and
  `PYTHONDONTWRITEBYTECODE=1`; (3) git missing → `emerge --getbinpkg
  dev-vcs/git`; then `exec "$@"`. Verified (measured): the cold first run
  takes 2:09 total and performs all three — tree present at
  `/var/db/repos/gentoo` with the three curated atoms visible, the venv's
  python imports `portage` (`portage.repository`, `portage.dbapi.porttree`),
  `git --version` works; git binpkg install wall time ~20 s. The immediate
  second run skips the tree via marker and content check and `uv sync` is a
  fast no-op; git re-installs (~20 s) because `compose run --rm` creates a
  fresh container filesystem — the check is `command -v git` (self-healing),
  not the marker alone. Also added during implementation (design issue
  found): ownership passes — the entrypoint runs the service as a managed
  child (TERM/INT forwarded) and chowns the persistent state (`/testing`,
  the tree mount) to `HOST_UID:HOST_GID` after assembly and again after the
  service exits, because services write root-owned files into the mounts
  while running; the Makefile targets pass the real ids, bare compose falls
  back to the mount point's existing owner. Without it the daemon- and
  emerge-created files are root/portage-owned and `make clean`'s `rm -rf
  trash` cannot recurse into them (measured: chown -R ≈ 0.3 s per pass).
- [x] 2.4 Verify the limits through the real compose file: start the
  `testing` service with a sleep command and inspect its cgroup scope.
  Verify: `cpuset.cpus.effective` reads `0-1` and `memory.max` reads
  `4294967296` under `/sys/fs/cgroup/system.slice/docker-<id>.scope/`.

## 3. Makefile targets

- [x] 3.1 Add `build_image` → `docker compose build` for `tests/container/`.
  Verify: `make build_image` exits 0 and the project image appears in
  `docker images`.
- [x] 3.2 Add `run_image` → foreground `docker compose run --rm server`,
  logs to the console (stderr-only logging convention unchanged). Verify:
  `make run_image` prints the server startup log and
  `curl -H 'Authorization: Bearer dev-placeholder-not-a-real-token'
  http://127.0.0.1:1337/health` returns 200; Ctrl-C stops it.
- [x] 3.3 Point `test-integration` at `docker compose run --rm testing`
  (building the image on demand) and make `test` = `test-unit` (host) +
  `test-integration` (container); both container-facing targets ensure the
  `trash/container/testing/` subdirs exist. Verify: `make test-integration`
  collects and runs the suite inside the container and propagates pytest's
  exit code.
- [x] 3.4 Extend `clean`: wipe `trash/` as today, then remove
  project-scoped Docker state — `docker compose -p mcp-gentoo-testing
  down --rmi all --volumes --remove-orphans` plus `docker image prune -f` —
  skipping the Docker part with a notice when no daemon is reachable. Never
  `docker system prune -a` (this machine hosts other projects). Verify: with
  a live container and the project image present, `make clean` removes both;
  with the daemon stopped, `make clean` still exits 0 with the notice;
  unrelated images survive.
- [x] 3.5 Add `clean_all`: everything `clean` does, plus `docker rmi
  gentoo/stage3:<pinned tag>`, `docker builder prune -f`, and `rm -rf .venv`.
  Pure wipe — the next `make install`/`build_image`/test run recreates what it
  needs. Verify: after `make clean_all`, `docker images` has no gentoo entry,
  `.venv` is gone, `docker system df` shows the builder cache near zero, and
  `make install` recreates the venv and its preflight passes.
- [x] 3.6 Update the Makefile preamble and `.PHONY` for the new targets and
  the changed `clean` contract (trash + project-scoped Docker state;
  `clean_all` owner-only full reset; the `.venv` deletion exception).
  Verify: the preamble matches design decision 8 and `make -n build_image
  run_image clean clean_all` prints the expected commands.

## 4. Test rewrites — isolation comes out

- [x] 4.1 Remove the `isolated` fixture from
  `tests/integration/test_package_sets.py`; mutation tests write the real
  `/etc/portage/sets` (the container runs as root; the product code already
  creates missing set directories). Verify: no `MCP_GENTOO_PORTAGE_CONFIG_ROOT`
  monkeypatch remains in the file and the sets tests pass under
  `make test-integration` in the container.
- [x] 4.2 Same for `tests/integration/test_package_search.py`: seeded set
  registries go to the real sets dir. Verify: the search tests pass in the
  container and no config-root fixture remains anywhere under
  `tests/integration/`.
- [x] 4.3 Host-side checks on the edited code. Verify: `make test-unit lint
  typecheck` all pass on the host (unit tests stay Gentoo-free).

## 5. Integration verification and docs

- [x] 5.1 Full integration suite green in the container, including the
  subprocess server harness talking over the container's loopback. Verify:
  `make test-integration` reports zero failures.
- [x] 5.2 Cold start: `make clean` then `make test-integration` recreates
  tree and venv from scratch and goes green. Verify: the post-clean run
  re-syncs the tree (record wall time; ~18 s expected on a good network) and
  the suite passes.
- [x] 5.3 End-to-end `make check`. Verify: exit 0 — install, lint, typecheck,
  test-unit, test-integration (container), doctor.
- [x] 5.4 Docs: README gains the Docker prerequisite and the container-based
  test/run flow plus the port-1337 conflict note between host `run` and
  `run_image`; `docs/test-packages.md` rewords "verified against the target
  host" to the container. Verify: `make doc` builds `--strict` and every
  README command works as written.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- Verify the archived result.