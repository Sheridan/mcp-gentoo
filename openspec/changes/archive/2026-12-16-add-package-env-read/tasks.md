# Tasks

## 1. Foundation (shared — landed during the spike phase)

- [x] 1.1 Read-only spike pinning the `package.env` loader grammar and the env-file resolution. Verification: the findings are recorded as trap 62 in `docs/portage-api-traps.md`; no code change.

## 2. Read core (`portage_env.py`)

- [x] 2.1 Implement the `portage_env.py` read core: scan `/etc/portage/package.env` through `config_files` (file+line provenance, single-file and directory forms), list the env files under `/etc/portage/env`, and the `list_configured_envs` path cross-referencing them (env files with referencing atoms and orphan flag; records with atom, env names, provenance, dangling flag), with the injected validator bound to the `package.env` loader grammar less USE brackets. Verification: unit tests with a fake validator and an `MCP_GENTOO_PORTAGE_CONFIG_ROOT` tmp root cover the listing (both sides), dangling and orphan flags, the atom filter, and absent/empty config; the suite stays Portage-independent.
- [x] 2.2 Implement the `portage_env.py` `inspect_env` path: exact-match env name → the env file path and status (exists / dangling) and every referencing atom with provenance and its full env list; an unknown env → a not-found result; read-only. Verification: unit tests cover referencing atoms, an existing file with no references, a referenced-but-missing (dangling) file, and an unknown env.
- [x] 2.3 Sanction `portage_env.py` in the boundary audit: add it to `ADAPTER_FILES` and extend `tests/unit/test_portage_boundary.py` with an env-path check so only `portage_env.py` references `/etc/portage/package.env` and `/etc/portage/env`. Verification: `tests/unit/test_portage_boundary.py` passes and flags any other module referencing the env paths.

## 3. Handler and capability docs

- [x] 3.1 Implement the `package_env.py` handler: the `list_configured_envs` and `inspect_env` tool schemas with docstrings carrying the atom grammar and status vocabulary, result shaping into the family `status`/`reason` contract with English-instruction reasons, and `register(server)` wired into `server.py`. Verification: unit tests confirm both tools register with the expected names and schemas and shape results per the specs, and the server tool list includes them.
- [x] 3.2 Write `docs/package-env.md` — the read tools, the status vocabulary, and the atom→env mapping / dangling / orphan semantics — with the api-reference entries. Verification: `make doc` builds and the page documents each tool and status.

## 4. Integration coverage

- [x] 4.1 Add `tests/integration` coverage for the read tools against an isolated config root: `list_configured_envs` (both sides, dangling/orphan, filter) and `inspect_env`, on real Portage. Verification: the integration tests pass against a tmp root, never the real `/etc/portage`.

## 5. Prompts, README, and final check

- [x] 5.1 Review and update `tests/prompts/` — the Covers blocks and the prompt text — for the two new read tools. Verification: `tests/unit/test_prompt_coverage.py` passes.
- [x] 5.2 Regenerate the README tools section between the `tools:start`/`tools:end` markers: a `package-env` block with `list_configured_envs` and `inspect_env` (first-sentence summaries, link to `docs/package-env.md`). Verification: manual review that the section equals `build_server(...).list_tools()` and every module links to its docs page.
- [x] 5.3 Run `make check`. Verification: `make check` exits 0 — ruff, mypy strict, the unit suite (including prompt coverage), and doctor all pass.

## Workflow follow-up

- Archive the change once the project's review requirements are satisfied; the `change.archive.completed` lifecycle then runs commit-and-push (see `openspec/config.yaml`).