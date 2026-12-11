# Proposal

## Why

The integration suite runs against the real host Gentoo installation, and the
isolation code in the tests keeps growing (tmp config roots, monkeypatched
`MCP_GENTOO_PORTAGE_CONFIG_ROOT`, subprocess servers that must never touch
host state). The agreed direction is to invert that: isolate once, in a
container built from a stock `gentoo/stage3` image, and let the container be
the isolation boundary. Then the tests can write where they like, the host
stays untouched by construction, and every developer gets the same Gentoo
userland instead of "whatever the host happens to be".

## What Changes

- **New `tests/container/` directory** holding everything needed to build and
  run the test container: `Dockerfile` (pinned `gentoo/stage3` base),
  `docker-compose.yml`, and an entrypoint script.
- **First-run assembly, idempotent.** On first container start the entrypoint
  checks and, if needed: fetches the Portage tree with `emerge-webrsync`,
  builds the project venv (`uv sync` with `--system-site-packages`, venv kept
  in a mount so the host `.venv` is never touched), and installs `git` (needed
  by the repository-sync tests landing with `add-repositories`; the current
  suite does not use it). Persistent state lives in bind mounts under
  `trash/container/testing/`.
- **Makefile**: new `build_image` (builds through compose so the image stays
  project-scoped), `run_image` (starts the server immediately, logs to the
  console, default configuration, host networking — the server binds loopback
  only by design, so a bridge port publish cannot reach it), and `clean_all`
  (owner-only full reset: everything `clean` removes, plus the base image,
  the host `.venv`, and the builder cache). `test-integration` runs the suite
  inside the container; `test` = unit tests on the host + integration tests in
  the container. Host `run`, `sudo_run`, `test-unit`, `lint`, `typecheck` are
  unchanged.
- **`make clean` extends** to project-scoped Docker state (compose containers,
  network, volumes, project images, dangling images). `clean` still degrades
  gracefully when no Docker daemon is present.
- **BREAKING (test workflow):** `make test-integration` / `make test` now
  require Docker with a running daemon; integration tests no longer run
  against the host's Gentoo installation. Unit tests are unaffected.
- **Isolation code removal:** the `isolated` fixtures in
  `tests/integration/test_package_sets.py` and `tests/integration/test_package_search.py`
  go away; mutation tests write to the real `/etc/portage/sets` inside the
  container. If container state gets corrupted, the container is recreated.
  `MCP_GENTOO_PORTAGE_CONFIG_ROOT` in `src/` stays — it is a product feature,
  not test scaffolding.
- **Resource limits** for both services: `cpuset: "0-1"` (2 physical cores —
  the sibling map puts 0–1 on distinct cores; the initial half-machine plan
  was walked back as too generous for tests) and `mem_limit: 4g`. The CFS
  quota (`cpus:`) is deliberately not used: it is broken on the current dev
  host (see below); the ADR records the anomaly and the workaround.
- **Docs:** new ADR (container test-isolation strategy, clean/clean_all
  contract, limits anomaly), README prerequisite (Docker), wording fix in
  `docs/test-packages.md` (safety properties are now verified against the
  container, not the host), Makefile preamble (clean contract change;
  container targets sanctioned).

## Capabilities

None. This change is pure tooling: it changes how and where the test suite
runs, not any observable behavior of the MCP server. No spec-level behavior
changes, so the change sets `skip_specs: true` in `.openspec.yaml`.

### New Capabilities

(none)

### Modified Capabilities

(none)

## Impact

- **Code:** `tests/integration/` (fixtures removed, mutation tests rewritten
  against the real sets dir); new `tests/container/` (Dockerfile, compose
  file, entrypoint); `Makefile` (new and changed targets). No changes under
  `src/` — server behavior, logging, and Portage access are untouched.
- **Conventions touched:** packaging (new container artifacts under
  `tests/`), Makefile contract (`clean` scope, new `clean_all`). Logging,
  Portage access, deployment, and secrets conventions are unaffected.
- **Host prerequisites:** Docker Engine with a running daemon and Docker
  Compose v2+. Disk budget: ~1.1 GB base image, ~600 MB tree, plus venv and
  caches — all under `tests/` image layers and `trash/container/testing/`.
- **Environment constraints verified on the target host** (spike, 2026-12-11,
  not assumed):
  - `gentoo/stage3:latest` (= dated tag `20261207`, t64 variant): Python
    3.14.10 (matches the host; project requires ≥3.12), Portage 3.0.83. The
    full Portage 3.x API surface the project imports is importable
    (`portage.config`, `portage.repository`, `portage.sync`, `portage.package`,
    `portage.const`, `portage.dbapi.porttree`, `portage.dbapi.vartree`).
  - The image carries no tree; the default `repos.conf`
    (`/usr/share/portage/config/repos.conf`) targets `/var/db/repos/gentoo`.
  - `emerge-webrsync` works out of the box: HTTP snapshot from
    `distfiles.gentoo.org` with gemato PGP verification (`gpg` is present).
    Measured: ~18 s / 246 MB transferred on a good network (minutes on a slow
    mirror), 606 MB tree, and all three curated test atoms
    (`app-editors/mg`, `app-text/html2text`, `net-misc/ipcalc-ng`) exist in
    the fresh tree.
  - Present in the image: `curl`, `wget`, `tar`, `xz`, `zstd`, `bzip2`,
    `patch`, `gpg`, `rsync`. Absent: `git` (installed at first run), `pip`
    (`ensurepip` reports pip 26.3, but its bootstrap hits the PEP 668
    externally-managed marker and refuses to install — found during
    implementation; uv is unpacked from a PyPI wheel instead).
  - Container networking reaches `distfiles.gentoo.org`, `pypi.org`, and
    `github.com`; it **cannot** reach `astral.sh` (the host can) — so `uv`
    must be installed from PyPI/ensurepip, never via the astral.sh script.
  - Limits on this host (kernel 6.18.52-gentoo, runc 1.4.3, systemd 261,
    Docker 29.9.0, cgroup v2 / systemd driver): `--memory 4g` works;
    `--cpus <n>` fails at container start (`cpu.max` missing from the
    container scope — reproduced with values 1 and 8); `--cpuset-cpus` works.
    Compose verified end-to-end: `cpuset: "0-7"` yields
    `cpuset.cpus.effective=0-7`, `mem_limit: 4g` yields `memory.max=4 GiB`.