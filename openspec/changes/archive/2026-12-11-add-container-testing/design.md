# Design

## Context

See proposal.md — Why, and the verified environment constraints in its Impact
section (spike of 2026-12-11 against `gentoo/stage3:latest` on the dev host).
The short version that shapes this design: the image carries Python 3.14.10
and Portage 3.0.83 with the full API surface the project imports; it carries
no tree, no `git`, and no `pip`; `emerge-webrsync` fetches a verified 606 MB
snapshot in ~18 s on a good network; container networking reaches the Gentoo
mirrors and PyPI but **not** astral.sh; and CPU-quota limits (`--cpus`) are
broken on this host while `cpuset` and memory limits work and were verified
end-to-end through compose.

## Goals / Non-Goals

**Goals:**

- Every developer (and future CI) runs the integration suite against the same
  reproducible Gentoo userland, with zero host mutation by tests.
- One idempotent entrypoint pattern: first container start assembles whatever
  is missing (tree, venv, git) and later starts are no-ops.
- `make` remains the single entry point; container lifecycle is fully
  orchestrated by Makefile targets, nothing to remember by hand.
- Test isolation code shrinks to what the product actually needs; the
  container is the isolation boundary.

**Non-Goals:**

- Running unit tests in the container (they stay host-side and Gentoo-free by
  the project's testing convention).
- Changing any server behavior, configuration surface, or security posture
  (loopback-only bind, DNS-rebinding protection, loopback allowlists all stay
  as-is).
- Setting up CI (the repo has none yet), publishing the image to a registry,
  or fixing the host's `--cpus` anomaly (documented, worked around).

## Decisions

### 1. Thin image on a pinned `gentoo/stage3` date tag

`FROM gentoo/stage3:<date-tag>` — pinned to a dated tag (`20261207` at spike
time; `latest` resolves to the same digest today), bumped consciously.
Alternatives considered: `latest` (silent drift between developers — rejected,
reproducibility is the whole point); `nomultilib` variant (398 MB vs 417 MB
compressed — 19 MB is not worth a different userland; rejected); building a
custom stage3 (maintenance burden; rejected). The Dockerfile installs only
what the image itself needs and nothing project-specific: `ensurepip`
bootstrap + a pinned `uv` (0.13.13, matching the host at spike time) from
PyPI. The astral.sh install script is **not** an option: it is unreachable
from containers on this network (verified), while PyPI and github.com are.

### 2. First-run assembly in the entrypoint, not in the image

The image stays thin; a small entrypoint script (`tests/container/entrypoint.sh`)
runs before the service command and performs idempotent checks, each guarded
by a marker file inside the persistent mount:

1. **Tree**: if `/var/db/repos/gentoo` is empty (bind mount, see decision 5),
   run `emerge-webrsync`. Measured ~18 s warm-network, minutes cold —
   acceptable once per mount lifetime.
2. **Environment**: `uv sync` into the mount-resident venv (see decision 4).
   `uv sync` is itself idempotent and cheap when the lockfile and cache are
   warm, so it runs unconditionally after the venv exists; marker only skips
   the cold path's bookkeeping.
3. **git**: if absent, `emerge --getbinpkg dev-vcs/git` (after the tree, since
   dependency resolution needs it). Current integration tests do not use git;
   the repository-sync tests landing with `add-repositories` will. Installing
   it here means that change inherits a ready container. Alternative
   considered: bake git at image build time — rejected, it would require the
   tree at build time, contradicting decision 2's runtime-sync choice.

Then `exec "$@"` — the container runs whatever the compose service asks for
(pytest, or the server). Alternatives considered: bake tree+venv into the
image (bigger images, stale tree, contradicts the user's explicit
first-run-check requirement); assemble at `docker build` time (same problems
plus build-container networking quirks); a systemd-style init (overkill).

### 3. Compose layout, project-scoped everything

`tests/container/docker-compose.yml` with `name: mcp-gentoo-testing` and two
services sharing the one image:

- `testing` — bridge networking (outbound NAT verified working for mirrors
  and PyPI), runs the integration suite: `pytest tests/integration`.
- `server` — `network_mode: host`, runs `mcp-gentoo-server` with the default
  committed configuration (`deployment/config.example.toml`, mounted as-is),
  logs to the console. This is what `run_image` starts.

`build_image` builds **through compose** (`docker compose build`) so the image
carries the project name and `clean` can remove it without hardcoded tags
(see decision 8). Test runs use `docker compose run --rm testing`; the
entrypoint makes every run self-healing.

### 4. Source mounted read-only; venv and caches live in the mount

The project source is bind-mounted read-only into the container. The venv is
created **outside** the source tree via `UV_PROJECT_ENVIRONMENT` pointing into
`trash/container/testing/venv` (uv cache likewise via `UV_CACHE_DIR`).
Rationale: the host `.venv` belongs to the host's interpreter and the project
convention keeps it at the root — a container `uv sync` writing to a mounted
`.venv` would clobber it; and root-owned `__pycache__`/`.pytest_cache` written
through a read-write mount would litter the repo. Read-only source +
`PYTHONDONTWRITEBYTECODE=1` + a pytest cache relocated to a container-local
path keeps the repo pristine by construction. Alternative considered: copy
source into the image (every code
change then needs `build_image` — rejected for the inner-loop test cycle).

### 5. Tree lives in a bind mount under `trash/container/testing/`

`trash/container/testing/portage-tree` is bind-mounted at
`/var/db/repos/gentoo` — the exact location the image's default `repos.conf`
(`/usr/share/portage/config/repos.conf`) expects, so no repos.conf override is
needed for the tree to be found; `make.profile` resolves once the tree exists.
Rationale: the entrypoint's "sync if needed" check is only meaningful if the
tree survives container recreation; a container-FS tree would re-sync on
every `compose up`. Alternatives considered: named volume (the user's
convention puts persistent mounts under `trash/container/testing/`, and
`clean` then wipes it in one move); mount the host's tree read-only (couples
the container to host state — defeats the purpose); tree in container FS
(re-sync cost on every recreation).

Ownership is part of the contract: the Makefile targets pre-create the mount
sources as the invoking user, and the entrypoint chowns the persistent state
to `HOST_UID:HOST_GID` twice — after assembly and again after the service
command exits, because services write into the mounts while they run (a
`--entrypoint`-overridden probe that wrote bytecode as root broke
`make clean` once — the second pass is the structural answer). The targets
pass the real ids; for bare compose use the default is the mount point's
existing owner (the targets create it as the invoking user), falling back to
1000. Without the chown, daemon- and emerge-created files are
root/portage-owned and the user's `rm -rf trash` cannot recurse into them —
the clean contract breaks (measured: chown -R ≈ 0.3 s per pass, negligible).

### 6. Limits: `cpuset: "0-1"` + `mem_limit: 4g`, not CPU quota

The requirement is "the container gets 2 cores" on a 16-thread host. The
initial plan was half the machine (8 cores); that was walked back during
review as too generous for a test workload — two physical cores keep the dev
machine responsive while the suite runs. CPU quota (`cpus: n`) is the
idiomatic mechanism but is **broken on this host**: runc fails at container
start because `cpu.max` is absent from the container's cgroup scope (kernel
6.18.52-gentoo + runc 1.4.3 + systemd 261 + Docker 29.9.0; reproduced with
values 1 and 8, both memory-only and quota runs). `cpuset` works and is
verified end-to-end through compose (the mechanism was proven at `0-7` with
`cpuset.cpus.effective=0-7` and `memory.max=4 GiB`; `0-1` uses the same
mechanism). The host's SMT sibling map is (0,8), (1,9), …, (7,15), so cpuset
`0-1` pins the container to **2 distinct physical cores** — not two threads of
one core. The same limits apply to both services (cgroup limits work under
host networking). Trade-offs accepted: pinning is hard — the container cannot
burst onto the host's other 14 threads, and CPU-bound phases get slower
(per-call full-tree scans in the search tests; xz extraction during
webrsync); widening the range is a one-line change if suite time ever hurts.
Memory stays at 4 GiB — tree scans are more memory-sensitive than
core-sensitive. If the docker/runc/kernel stack is ever fixed so quota
works, switching `cpuset` → `cpus` is also a one-line change; ADR 0011
records the anomaly and the chosen range.

### 7. `run_image` uses host networking

The server binds loopback only — the config loader rejects wildcard addresses
outright (security posture, `src/mcp_gentoo/config.py`), so a bridge-network
port publish cannot reach it. Options were host networking or an in-container
socat forwarder. Host networking wins: zero extra moving parts, the default
committed config works as-is (binds `127.0.0.1:1337`, which with host
networking **is** the host's loopback), and the loopback-only DNS-rebinding
posture is untouched. Trade-offs accepted: the container shares the host netns
(fine for a manual-testing container), and port 1337 conflicts with a
simultaneously running host `make run` (documented; the two are alternative
ways to run the same server). Integration tests need no publishing at all —
they talk to their own server inside the container over loopback.

### 8. `clean` vs `clean_all` contract

- `make clean` — daily reset: wipes `trash/` (recreating `trash/opencode/`)
  and removes **project-scoped** Docker state only:
  `docker compose -p mcp-gentoo-testing -f tests/container/docker-compose.yml
  down --rmi all --volumes --remove-orphans`, then `docker image prune -f`
  (dangling images from failed builds). It skips the Docker part with a notice
  when no daemon is reachable, so `clean` never fails on a Docker-less
  machine. **Never** `docker system prune -a`: this machine hosts other
  projects' images (verified), and project-scoped removal is achievable
  without it.
- `make clean_all` — owner-only full reset: everything `clean` removes, plus
  the pinned base image (`docker rmi gentoo/stage3:<tag>`), the daemon-wide
  builder cache (`docker builder prune -f` — BuildKit cache carries no
  project labels, so it belongs only in the target that is explicitly nuclear),
  and the host `.venv` (`rm -rf .venv`). Both targets are pure wipes: the next
  `make install` / `build_image` / test run recreates whatever they need
  (re-sync after `clean` costs ~18 s measured; `clean_all` also re-creates the
  host venv via `make install`).
- Deleting `.venv` in `clean_all` is a documented, deliberate exception to the
  ".venv stays at the project root" convention; the Makefile preamble and the
  ADR say so, so no future reader thinks the target broke the rule.

### 9. Isolation fixtures go; the container is the boundary

The `isolated` fixtures (tmp config root via
`MCP_GENTOO_PORTAGE_CONFIG_ROOT`) exist in `test_package_sets.py` and
`test_package_search.py` to protect the **host**. Inside a disposable
container that protection is structural, so the fixtures are deleted and
mutation tests write to the real `/etc/portage/sets`. The product code already
creates missing set directories (`os.makedirs(exist_ok=True)` — verified), and
the fresh container ships no sets, so the first write is also the clean-slate
guarantee. Per-test hygiene that protects *tests* (unique names, teardown
deletes that already exist) stays; container state corruption is answered by
recreation (`compose down` + run), which is the accepted model. The env var
and its plumbing in `src/` stay — product feature, not test scaffolding.
The subprocess server harness in `conftest.py` also stays: it is the test
harness, not isolation, and works unchanged inside the container (tests and
their servers share the container loopback).

### 10. Make target composition

`test-integration` becomes `docker compose run --rm testing` (auto-builds if
the image is missing). `test` = `test-unit` (host, unchanged) +
`test-integration` (container). `check` keeps its composition. Host
`run`/`sudo_run`/`doctor`/`install` are untouched. `make test-integration`
tolerating exit code 5 stays until the suite actually collects — moot now that
tests exist, but harmless.

## Risks / Trade-offs

- **Host `--cpus` anomaly could bite other tooling** → documented in the ADR
  with evidence; our workaround (cpuset) is verified; if the stack gets fixed,
  quota becomes a one-line switch.
- **webrsync mirror speed varies** (18 s measured, minutes ETA observed on a
  cold mirror) → the tree persists in the mount, so the cost is paid once per
  mount lifetime; entrypoint fails loudly with the sync output rather than
  hanging silently.
- **PyPI from containers is reachable but slow-ish** (~2 MB/s observed on a
  50 MB index page) → uv is pinned and installed once at build; uv cache
  lives in the mount so `uv sync` is warm on subsequent runs.
- **git binpkg install size/time unknown** (pulls perl & deps) → measured in
  the implementation task; fallback documented (defer git to the change that
  needs it) rather than guessed.
- **Root-owned files in `trash/container/testing/`** (venv, cache, tree) →
  contained: `trash/` is gitignored and wiped by `clean`; the source mount is
  read-only so nothing root-owned lands in the repo.
- **Port 1337 conflict** between host `make run` and `run_image` → documented
  in README; they are alternative ways to run the same server.
- **Pinned tag drift** → deliberate bumps only; the ADR states how to update.
- **Docker becomes a hard prerequisite for integration tests** → flagged
  **BREAKING** in the proposal; Docker-less machines keep unit/lint/typecheck.

## Migration Plan

No deployed service changes. On merge: developers run `make build_image`
once (or simply `make test-integration`, which builds on demand); the first
run pays tree-sync + venv assembly (tens of seconds warm-network). Rollback is
`git revert` of the change — the old host-based integration path is deleted,
so rollback restores it wholesale; no data migration is involved (container
state lives in `trash/`).

## Open Questions

- Whether `make doctor` should additionally report Docker availability (nice
  to have; does not change the approach or the task breakdown).
- Whether to eventually switch the base to the `nomultilib` variant (19 MB
  smaller; cosmetic).
- Exact integration points for the `add-repositories` sync tests with this
  container (that change owns them; this one only guarantees git + network +
  tree exist).