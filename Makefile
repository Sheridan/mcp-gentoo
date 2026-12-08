# mcp-gentoo — the single entry point for base operations.
#
# A thin wrapper over uv and ruff: no build logic lives here, and nothing in
# this file deploys or mutates the host. The venv needs --system-site-packages
# so the system `portage` is importable (design decision 2); `install` owns
# that flag so nobody has to remember it.

UV := uv

.PHONY: install lint format typecheck test test-unit test-integration doc \
        clean release run check doctor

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
## nothing else; in particular it never removes project-root dotfiles, since
## a development credential will live there later (design decision 10).
clean:
	rm -rf trash
	mkdir -p trash/opencode

## Placeholder: fails until the release process is defined.
release:
	@echo "make release is not implemented yet: the release process is not defined." >&2
	@echo "Define the process first, then replace this target." >&2
	@exit 1

## Placeholder: fails until the server exists. The real target lands with the
## mcp-server-base change.
run:
	@echo "make run is not available yet: the MCP server lands with the mcp-server-base change." >&2
	@exit 1

## Run every check: environment, lint, types, tests.
check: install lint typecheck test-unit test-integration doctor

## Preflight: verify this environment can support the project.
doctor:
	$(UV) run python tools/check_env.py