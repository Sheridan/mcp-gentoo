# mcp-gentoo — the single entry point for base operations.
#
# A thin wrapper over uv, ruff, and docker compose: no build logic lives
# here, and nothing in this file deploys. The container targets manage this
# project's Docker state only — its own images, containers, networks, and
# volumes — and never a machine-wide prune: this machine may host other
# projects. `clean_all` is the owner-only exception that goes further (base
# stage3 image, builder cache, host .venv — a deliberate exception to
# ".venv stays at the root"). Container test strategy: docs/adr/0011.
# The venv needs --system-site-packages so the system `portage` is
# importable (design decision 2); `install` owns that flag so nobody has to
# remember it.

UV := uv

# The container test environment (tests/container/docker-compose.yml):
# one compose project for the integration suite and the manual server.
CONTAINER := docker compose --file tests/container/docker-compose.yml

# The QEMU test environment (openspec change add-qemu-testing, ADR 0014):
# thin wrappers over tests/qemu/*.sh — the Makefile holds no build logic.
QEMU := tests/qemu

# Persistent container state lives under trash/ (gitignored, wiped by
# clean). The container targets create the mount sources as the invoking
# user — the Docker daemon would otherwise create them root-owned, and
# `rm -rf trash` cannot recurse into root-owned directories.
CONTAINER_STATE := trash/container/testing/portage-tree \
                   trash/container/testing/venv \
                   trash/container/testing/cache \
                   trash/container/testing/markers

.PHONY: install lint format typecheck test test-unit test-integration doc \
        clean clean_all release run sudo_run check doctor \
        build_image run_image \
        qemu_create qemu_start qemu_stop qemu_ssh qemu_test \
        qemu_connect_info qemu_vnc

## Create the venv (with --system-site-packages), sync dependencies, and run
## the environment preflight so a broken environment fails here, not at runtime.
install:
	@grep -q 'include-system-site-packages = true' .venv/pyvenv.cfg 2>/dev/null \
		|| $(UV) venv --system-site-packages --clear
	$(UV) sync
	@$(UV) run python tools/check_env.py

## Lint (rules + formatting) with ruff.
lint:
	$(UV) run ruff check .
	$(UV) run ruff format --check .

## Reformat and autofix with ruff.
format:
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

## Type-check with mypy (strict).
typecheck:
	$(UV) run mypy

## Run the whole test suite: unit tests on the host, integration tests in
## the container (the container is the isolation boundary — ADR 0011).
test: test-unit test-integration

## Run unit tests only (no Gentoo or Portage required).
test-unit:
	$(UV) run pytest tests/unit

## Run integration tests inside the container. The image builds on demand;
## the cold first run assembles tree, venv, and git inside it (minutes),
## warm runs take seconds. Exit code 5 means "no tests collected yet"; that
## is tolerated until the first integration suite lands.
test-integration:
	@mkdir -p $(CONTAINER_STATE)
	HOST_UID=$$(id -u) HOST_GID=$$(id -g) $(CONTAINER) run --rm testing || [ $$? -eq 5 ]

## Build the documentation site (mkdocs + mkdocstrings).
doc:
	$(UV) run mkdocs build --strict

## Empty trash/ — the sanctioned scratch directory, tool caches, and the
## container's persistent state (tree, venv, uv cache) — and remove this
## project's Docker state: the compose project's containers, network,
## volumes, images, and dangling layers. Touches nothing else; in
## particular it never touches deployment/ (the committed example
## configuration lives there and must survive every clean — design decision
## 5 in the mcp-server-base change) and never runs a machine-wide
## `docker system prune` (other projects live on this machine). With no
## Docker daemon reachable the container part is skipped with a notice.
## The next `make test-integration` / `make build_image` re-assembles
## everything the clean removed.
clean:
	rm -rf trash
	mkdir -p trash/opencode
	@if docker info >/dev/null 2>&1; then \
		$(CONTAINER) down --rmi all --volumes --remove-orphans; \
		docker image prune -f; \
	else \
		echo "make clean: no Docker daemon reachable — skipping container cleanup"; \
	fi

## Owner-only full reset: everything `clean` removes, plus the base
## gentoo/stage3 image(s), the daemon-wide BuildKit cache (layers carry no
## project labels, so they are only safe to sweep here), the host
## .venv — a deliberate exception to ".venv stays at the project root" —
## and the durable QEMU test state (.qemu/, after stopping a running VM so
## qemu never writes into deleted files; openspec change add-qemu-testing).
## Pure wipe: `make install` recreates the venv, `make build_image`
## re-pulls the base, the next test run re-assembles the tree.
clean_all: qemu_stop clean
	rm -rf .qemu
	@if docker info >/dev/null 2>&1; then \
		docker images --format '{{.Repository}}:{{.Tag}}' gentoo/stage3 | xargs -r docker rmi \
			|| echo "make clean_all: warning — some gentoo/stage3 images are still referenced by containers; remove them and re-run"; \
		docker builder prune -f; \
	else \
		echo "make clean_all: no Docker daemon reachable — skipping Docker cleanup"; \
	fi
	rm -rf .venv

## Placeholder: fails until the release process is defined.
release:
	@echo "make release is not implemented yet: the release process is not defined." >&2
	@echo "Define the process first, then replace this target." >&2
	@exit 1

## Run the server in the foreground over Streamable HTTP, using the committed
## development example configuration read as-is (design decision 5 in the
## mcp-server-base change): no generation step, no gitignored copy. Listens
## on loopback port 1337 with the placeholder credential from that file.
run:
	$(UV) run mcp-gentoo-server --config deployment/config.example.toml

## Run the same foreground server as root, via sudo. Root is the privilege the
## package-set write tools need: `create_set`/`add_to_set`/`remove_from_set`/
## `delete_set` create and edit files under /etc/portage/sets, which a
## non-root `run` cannot. The integration suite no longer needs this
## workaround — it runs as root inside the container (ADR 0011); `sudo_run`
## is for running the server as root on the host itself. The venv's entry
## point is invoked directly rather than `$(UV) run`: sudo does not carry the
## user's PATH (uv is user-installed, outside sudo's secure_path), and
## `sudo uv run` would resolve a root-owned environment. `install` first
## guarantees the venv — and its preflight — so the root run never starts
## against a half-built one. Same development example configuration and
## loopback bind as `run`.
sudo_run: install
	sudo .venv/bin/mcp-gentoo-server --config deployment/config.example.toml

## Build the container test image (tests/container/Dockerfile). Building
## through compose keeps the image project-scoped — which is what `clean`
## removes without hardcoded tags.
build_image:
	$(CONTAINER) build

## Run the MCP server inside the container in the foreground, logs to the
## console. Host networking: the server binds loopback only by design (the
## config loader rejects wildcards), so 127.0.0.1:1337 here IS the host's
## loopback — it conflicts with a simultaneously running host `run` by
## design; the two are alternative ways to run the same server. Default
## committed configuration, placeholder credential.
run_image:
	@mkdir -p $(CONTAINER_STATE)
	HOST_UID=$$(id -u) HOST_GID=$$(id -g) $(CONTAINER) run --rm server

## Run every check: environment, lint, types, tests.
check: install lint typecheck test-unit test-integration doctor

## Preflight: verify this environment can support the project.
doctor:
	$(UV) run python tools/check_env.py

## --- QEMU test environment (openspec change add-qemu-testing, ADR 0014) ----
## Thin wrappers over tests/qemu/*.sh; the Makefile holds no build logic.
## `make qemu_test` is the full cycle (first boot installs Gentoo into the
## golden image); `make clean` preserves .qemu/, `make clean_all` removes it.

qemu_create:
	$(QEMU)/create.sh

qemu_start:
	$(QEMU)/start.sh

qemu_stop:
	$(QEMU)/stop.sh

## Interactive shell in the running VM (pass a command via `make qemu_ssh`
## arguments or use tests/qemu/ssh.sh directly for one-offs).
qemu_ssh:
	$(QEMU)/ssh.sh

qemu_test:
	$(QEMU)/test.sh

qemu_connect_info:
	$(QEMU)/connect-info.sh

qemu_vnc:
	$(QEMU)/vnc.sh