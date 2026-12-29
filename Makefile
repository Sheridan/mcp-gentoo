# mcp-gentoo — the single entry point for base operations.
#
# A thin wrapper over uv and ruff: no build logic lives here, and nothing
# in this file deploys. `clean_all` is the owner-only exception that goes
# further (host .venv — a deliberate exception to ".venv stays at the
# root"). Test strategy: `make test` / `make check` run the unit tests on
# the host; the integration suite runs in the QEMU VM via `make qemu_test`
# (docs/adr/0014). Audit strategy: `make audit` checks the locked
# dependency tree against PyPI/OSV (pip-audit, needs network) and stays
# deliberately out of `check`, so the host check remains network-free.
# The venv needs --system-site-packages so the system `portage` is
# importable (design decision 2); `install` owns that flag so nobody has to
# remember it.

UV := uv

# The QEMU test environment (openspec change add-qemu-testing, ADR 0014):
# thin wrappers over tests/qemu/*.sh — the Makefile holds no build logic.
QEMU := tests/qemu

.PHONY: install lint format typecheck test test-unit doc \
        clean clean_all release run sudo_run check doctor audit \
        qemu_create qemu_start qemu_stop qemu_ssh qemu_test qemu_serve \
        qemu_emerge qemu_logs qemu_connect_info qemu_vnc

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

## Run the whole test suite: unit tests on the host. The integration suite
## needs a real Gentoo system and runs in the QEMU VM — `make qemu_test`
## (docs/adr/0014).
test: test-unit

## Run unit tests only (no Gentoo or Portage required).
test-unit:
	$(UV) run pytest tests/unit

## Build the documentation site (mkdocs + mkdocstrings).
doc:
	$(UV) run mkdocs build --strict

## Empty trash/ — the sanctioned scratch directory and the tool caches,
## including the QEMU environment's scratch (ISO cache, storage disks, run
## overlay, logs), which is recreated on demand. Touches nothing else; in
## particular it never touches deployment/ (the committed example
## configuration lives there and must survive every clean — design decision
## 5 in the mcp-server-base change) and preserves the durable QEMU state in
## .qemu/ (`make clean_all` is what removes that, after stopping a VM).
clean:
	rm -rf trash
	mkdir -p trash/opencode

## Owner-only full reset: everything `clean` removes, the durable QEMU test
## state (.qemu/, after stopping a running VM so qemu never writes into
## deleted files; openspec change add-qemu-testing), and the host .venv — a
## deliberate exception to ".venv stays at the project root". Pure wipe:
## `make install` recreates the venv and the next `make qemu_test` re-installs
## the VM from the minimal ISO.
clean_all: qemu_stop clean
	rm -rf .qemu
	rm -rf .venv

## The release gate-runner (ADR 0040): verifies, never mutates. One recipe
## invoking the five verification targets in order — recipe invocations, not
## prerequisites, so the chain stays sequential under `make -j` and
## `make -n release` prints the five gates deterministically. The recipe adds
## no mutation of its own; the chained targets keep their existing behavior.
## All release mutations (version bump, tag, GitHub release, ebuild PR) are
## the release skill's job (.opencode/skills/release/SKILL.md), under operator
## gates. The qemu gates hard-fail without /dev/kvm (ADR 0034) — a KVM-less
## host cannot run the full gate.
release:
	$(MAKE) check
	$(MAKE) audit
	$(MAKE) qemu_test
	$(MAKE) qemu_emerge
	$(MAKE) doc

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
## workaround — it runs as root inside the test VM (ADR 0014); `sudo_run`
## is for running the server as root on the host itself. The venv's entry
## point is invoked directly rather than `$(UV) run`: sudo does not carry the
## user's PATH (uv is user-installed, outside sudo's secure_path), and
## `sudo uv run` would resolve a root-owned environment. `install` first
## guarantees the venv — and its preflight — so the root run never starts
## against a half-built one. Same development example configuration and
## loopback bind as `run`.
sudo_run: install
	sudo .venv/bin/mcp-gentoo-server --config deployment/config.example.toml

## Run every check: environment, lint, types, unit tests. Host-only — the
## integration suite needs a real Gentoo system and runs in the QEMU VM
## (`make qemu_test`, ADR 0014).
check: install lint typecheck test-unit doctor

## Preflight: verify this environment can support the project.
doctor:
	$(UV) run python tools/check_env.py

## Audit the locked dependency tree for known vulnerabilities (pip-audit
## against PyPI/OSV). Exports the lock into trash/ (scratch convention —
## `make clean` sweeps it) and audits every pinned package, dev group
## included. --locked makes a stale lock fail here loudly instead of being
## silently re-locked. Needs network — deliberately not part of `check`,
## so the host check stays network-free.
audit:
	mkdir -p trash
	$(UV) export --format requirements.txt --locked --no-emit-project \
		--no-hashes -o trash/requirements-audit.txt >/dev/null
	$(UV) run pip-audit -r trash/requirements-audit.txt --no-deps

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

## Verify the emerge installation path in the QEMU VM (openspec change
## add-gentoo-packaging): connect the project overlay, emerge
## app-admin/mcp-gentoo, and assert the gentoo-packaging spec's observable
## behavior — layout, configuration bootstrap, service ordering and opt-in
## enablement. Success restores the fixture unit and stops the VM; failure
## leaves it running for debugging.
qemu_emerge:
	$(QEMU)/emerge.sh

## Bring the test VM up as a live mcp-gentoo server session: boot (or reuse
## a running VM), sync the current working tree into it, start
## mcp-gentoo.service, print the connection parameters, and stream the logs.
## Ctrl-C stops the session and the VM. The first run without a golden image
## installs Gentoo first (10-25 min).
qemu_serve:
	$(QEMU)/serve.sh

## Stream the test environment's logs live: the serial console, the
## mcp-gentoo service journal (in-VM, needs a running VM), and the pytest
## output of a running cycle. Unavailable sources are reported and skipped;
## Ctrl-C stops everything.
qemu_logs:
	$(QEMU)/logs.sh

qemu_connect_info:
	$(QEMU)/connect-info.sh

qemu_vnc:
	$(QEMU)/vnc.sh