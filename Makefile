# mcp-gentoo — the single entry point for base operations.
#
# A thin wrapper over uv and ruff: no build logic lives here, and nothing in
# this file deploys or mutates the host. The venv needs --system-site-packages
# so the system `portage` is importable (design decision 2); `install` owns
# that flag so nobody has to remember it.

UV := uv

.PHONY: install lint format typecheck test test-unit test-integration doc \
        clean release run sudo_run check doctor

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

## Run the whole test suite (unit + integration).
test:
	$(UV) run pytest tests

## Run unit tests only (no Gentoo or Portage required).
test-unit:
	$(UV) run pytest tests/unit

## Run integration tests. Exit code 5 means "no tests collected yet"; that is
## tolerated until the first integration suite lands.
test-integration:
	$(UV) run pytest tests/integration || [ $$? -eq 5 ]

## Build the documentation site (mkdocs + mkdocstrings).
doc:
	$(UV) run mkdocs build --strict

## Empty trash/ — the sanctioned scratch directory and tool caches. Touches
## nothing else; in particular it never touches deployment/ (the committed
## example configuration lives there and must survive every clean — design
## decision 5 in the mcp-server-base change).
clean:
	rm -rf trash
	mkdir -p trash/opencode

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
## non-root `run` cannot (the integration suite isolates a config root for the
## very same reason). The venv's entry point is invoked directly rather than
## `$(UV) run`: sudo does not carry the user's PATH (uv is user-installed,
## outside sudo's secure_path), and `sudo uv run` would resolve a root-owned
## environment. `install` first guarantees the venv — and its preflight — so
## the root run never starts against a half-built one. Same development
## example configuration and loopback bind as `run`.
sudo_run: install
	sudo .venv/bin/mcp-gentoo-server --config deployment/config.example.toml

## Run every check: environment, lint, types, tests.
check: install lint typecheck test-unit test-integration doctor

## Preflight: verify this environment can support the project.
doctor:
	$(UV) run python tools/check_env.py