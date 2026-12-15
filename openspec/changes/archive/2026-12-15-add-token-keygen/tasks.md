# Tasks

## 1. Shared config constant

- [x] 1.1 Add `DEV_PLACEHOLDER_TOKEN = "dev-placeholder-not-a-real-token"`
  to `src/mcp_gentoo/config.py` with a docstring tying it to
  `deployment/config.example.toml` (design decision 3); verification:
  `make typecheck` passes, and a new unit test parses the committed example
  with `tomllib` and asserts `server.token == DEV_PLACEHOLDER_TOKEN` — the
  reconciliation test passes.

## 2. The mcp-gentoo-keygen utility

- [x] 2.1 Scaffold `src/mcp_gentoo_keygen/` (package docstring plus
  `__main__.py` with argparse: `-C, --config` defaulting to
  `PRODUCTION_CONFIG_PATH`, `-f, --force`), register
  `mcp-gentoo-keygen = "mcp_gentoo_keygen.__main__:main"` in
  `[project.scripts]`, and add `src/mcp_gentoo_keygen` to the wheel packages
  in `pyproject.toml`; verification: `uv sync` then
  `uv run mcp-gentoo-keygen --help` exits 0 and lists both options with the
  production path shown as the default.

- [x] 2.2 Implement target validation and the in-place write: pre-parse with
  `tomllib` (missing file → refuse naming the expected path and create
  nothing; not valid TOML → refuse naming the file; `[server]` without a
  `token` key → refuse naming the key), locate the `token` assignment inside
  `[server]` (tolerant of whitespace and both string-quote styles; refuse
  rather than guess when it cannot be located), replace that one line with a
  canonical `token = "<value>"` where the value is
  `secrets.token_urlsafe(32)`, write atomically (temp file in the same
  directory, original mode copied, `os.replace`), then re-parse and assert
  `server.token` equals the new value before reporting success;
  verification: unit tests under `tests/unit/` with `tmp_path` fixtures —
  each refusal names its reason and leaves the file byte-identical or
  absent, and a successful run replaces only the token line (comments and
  every other key unchanged) with the result loading cleanly through
  `mcp_gentoo.config.load_config`.

- [x] 2.3 Implement the confirmation semantics from the
  `credential-generation` spec: TTY + real credential + no `-f` →
  interactive prompt (decline leaves the file unchanged, reports that the
  credential was not changed, exit non-zero); credential equal to
  `DEV_PLACEHOLDER_TOKEN` → replace without prompting; `-f` → replace
  without prompting; non-TTY stdin → proceed without prompting and report as
  usual; verification: unit tests with an injected fake stdin covering all
  five branches (TTY accept, TTY decline, placeholder, `-f`, non-TTY) —
  every spec scenario has a matching passing test.

- [x] 2.4 Implement outcome reporting: reports go through
  `mcp_gentoo.logging_setup.setup_logging` (success names the configuration
  file written; every refusal and failure names its reason), the exit code is
  0 only when a credential was saved, and no code path prints or logs a
  credential value (design decisions 6–7); verification: unit tests that
  capture stdout and stderr and assert (a) the success report names the
  file, (b) each failure report names its reason, (c) no captured output
  contains the generated or pre-existing token value, (d) exit codes match
  the spec.

## 3. Server flag alias

- [x] 3.1 Add the `-C` short alias to the existing `--config` argument in
  `src/mcp_gentoo/__main__.py` (same default, no behavior change — design
  decision 8); verification: `uv run mcp-gentoo-server --help` shows the
  alias next to `--config`, and a unit test asserting `_parse_args(["-C",
  p]).config == Path(p)` passes.

## 4. Documentation

- [x] 4.1 Update the Rotation section of `docs/deployment.md`: credential
  generation and replacement now go through `mcp-gentoo-keygen` (`-C` to
  select the file, `-f` for scripted replacement), and the restart step
  (`systemctl restart mcp-gentoo`) stays; verification: `make doc` builds
  without errors and the section names the utility and flags exactly as
  implemented.

## 5. Integration verification

- [x] 5.1 End-to-end smoke run: copy `deployment/config.example.toml` to a
  scratch path under `trash/`, run `uv run mcp-gentoo-keygen -C <scratch>`
  (non-TTY), and confirm the placeholder is replaced, the scratch file loads
  through `load_config`, and neither stream contains the token; verification:
  the three observations hold on the scratch copy.

- [x] 5.2 Full gate: run `make check`; verification: exit 0 (install, lint,
  typecheck, test-unit, doctor all pass with the change in place).

## Workflow follow-up

- Archive the change once implementation is merged; the lifecycle's
  commit-and-push action runs automatically on archive completion.