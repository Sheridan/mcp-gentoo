# 0011. Container test isolation

> **Superseded by [ADR 0014](0014-qemu-test-environment.md).** The QEMU VM is
> the single integration test tier; the container tier described here was
> removed by the `remove-container-testing` change. The decision record is
> kept because one part of it still stands: the per-test isolation fixtures
> were deleted on the argument that the environment is disposable — that
> argument now rests on the VM's overlay, and it is why the mutation tests
> still write the real `/etc/portage/sets`.

The integration suite needs real Portage: a real tree, a real VDB, a real
`/etc/portage`. Run against a host, that forced the tests to grow protection
machinery — temporary config roots via `MCP_GENTOO_PORTAGE_CONFIG_ROOT`,
fixtures keeping every mutation away from host state. This ADR records the
decision to stop protecting the host per test and instead isolate the whole
suite once, in a container built from a stock Gentoo stage3 image. The
container is the isolation boundary; everything inside it is disposable.

**The suite runs inside a pinned `gentoo/stage3` container.** The base image
is pinned to a dated tag (`20261207` at adoption time), bumped consciously —
`latest` was rejected because it drifts silently between developers. The pin
was verified against the target host rather than assumed: the image carries
Python 3.14.10 (matching the host; the project requires ≥3.12) and Portage
3.0.83, and the full Portage 3.x surface the project imports
(`portage.config`, `portage.repository`, `portage.sync`, `portage.package`,
`portage.const`, `portage.dbapi.porttree`, `portage.dbapi.vartree`) imports
cleanly from it. A custom stage3 build was rejected as maintenance burden; the
smaller `nomultilib` variant was rejected because 19 MB is not worth a
different userland.

**A thin image assembles itself on first run.** The Dockerfile installs only
a pinned `uv`, unpacked straight from a PyPI wheel: stage3's python is PEP
668 "externally managed", so no pip bootstrap is possible (verified —
ensurepip's install refuses), and uv is a self-contained binary anyway. The
uv project's own install-script host is unreachable from containers on the
dev network (verified: the host reaches it, the container does not) while
PyPI and the Gentoo mirrors are reachable. An entrypoint then
performs idempotent checks, each content- or command-based so a wiped mount
re-assembles instead of trusting a stale marker: the tree via
`emerge-webrsync` (measured: verified snapshot, ~18 s / 246 MB transferred on
a good network, 606 MB unpacked, and every curated test atom in
`tests/packages_for_tests` present); the project venv via `uv sync` with
`--system-site-packages`, so the system `portage` is importable exactly as on
the host (ADR 0001's pattern, containerized); and `git` via binpkg `emerge`
for the repository-sync tests. Baking tree and venv into the image was
rejected: bigger images, a stale tree, and a rebuild on every dependency
change.

**Persistent state lives under `trash/container/testing/`.** Tree, venv, uv
cache, and markers are bind mounts — gitignored, and wiped by `make clean`
along with everything else (the next run re-assembles; that cost is measured
and accepted). The mount sources are pre-created as the invoking user by the
Makefile targets, and the entrypoint chowns the persistent state back to the
host user after assembly and again after the service command exits — a
root-owned tree would make `rm -rf trash`, the clean contract itself, fail on
the user's own machine (measured: chown -R ≈ 0.3 s per pass, negligible). The project source is mounted read-only, with
bytecode writing disabled and the pytest cache relocated to a container-local
path, so nothing root-owned lands in the repository.

**Limits are two physical cores and 4 GiB, via cpuset and memory — not CPU
quota.** `cpuset: "0-1"` pins the container to two distinct physical cores
(the host's SMT sibling map is (0,8), (1,9), …, (7,15), so 0–1 are two cores,
not two threads of one); `mem_limit: 4g` caps memory. The initial plan was
half the machine — eight cores — walked back in review as too generous for a
test workload. CPU quota (`cpus:`) is the idiomatic mechanism but is broken on
the current dev host: runc fails at container start because `cpu.max` is
absent from the container's cgroup scope (kernel 6.18.52-gentoo, runc 1.4.3,
systemd 261, Docker 29.9.0, cgroup v2 with the systemd driver; reproduced at
quota values 1 and 8, while memory-only and cpuset runs start fine). The
anomaly is recorded here so it is not re-litigated blindly; if the
docker/runc/kernel stack is fixed, switching `cpuset` → `cpus` is a one-line
change. The mechanism was verified end-to-end through compose:
`cpuset.cpus.effective` and `memory.max` in the container's cgroup scope read
exactly the configured values.

**`run_image` serves the loopback-only server over host networking.** The
server binds loopback only by design — the config loader rejects wildcard
addresses, which is the transport-security posture, not an oversight — so a
bridge-network port publish cannot reach it. An in-container forwarder
(socat) was rejected as extra moving parts for a manual-testing container.
Host networking puts the default committed configuration's `127.0.0.1:1337`
on the host's loopback directly. Accepted costs: a shared network namespace,
and a port conflict with a simultaneously running host `make run` — the two
are alternative ways to run the same server.

**`clean` is project-scoped; `clean_all` is total.** `clean` wipes `trash/`
and removes only Docker entities this project's compose file names
(containers, network, volumes, the built image, dangling layers), skipping
the Docker part with a notice when no daemon is reachable. `docker system
prune -a` is never used: the dev machine hosts other projects' images.
`clean_all` — owner-only — additionally removes the base `gentoo/stage3`
images, the daemon-wide builder cache (BuildKit carries no project labels, so
it belongs only in the explicitly nuclear target), and the host `.venv`.
Deleting `.venv` is a deliberate, documented exception to the "scratch in
trash/, `.venv` at the root" convention: `clean_all` exists to prove the
project rebuilds from absolute zero, and both targets are pure wipes — the
next `make install` / `build_image` / test run recreates what they removed.

**The isolation fixtures go; the container is the boundary.** The per-test
`MCP_GENTOO_PORTAGE_CONFIG_ROOT` fixtures in the sets and search suites exist
to protect the host; inside a disposable container that protection is
structural, so the fixtures are deleted and mutation tests write the real
`/etc/portage/sets`. The env var and its plumbing in `src/` stay — it is a
product feature, not test scaffolding. Container state corruption is answered
by recreation, not by fixtures.

Rejected alternatives: per-test host protection fixtures (replaced by the
container boundary); tree and venv baked into the image (size, staleness,
rebuild churn); `uv` from astral.sh (unreachable from containers, verified);
CPU quota for the core limit (broken on the target host — evidence above); a
socat forwarder for `run_image` (extra moving parts); `docker system prune -a`
for cleanup (destroys other projects on a shared machine).