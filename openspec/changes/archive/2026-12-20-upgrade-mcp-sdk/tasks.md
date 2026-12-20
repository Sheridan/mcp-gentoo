# Tasks

## 1. Dependency bump

- [x] 1.1 Raise the `mcp` floor in `pyproject.toml` to `mcp>=2.4,<3` and re-lock with uv. Verification: `uv.lock` resolves `mcp` and `mcp-types` to 2.4.0, and `uv lock --check` passes.
- [x] 1.2 Sync the venv and confirm the environment gates. Verification: `.venv/bin/python -c "import importlib.metadata as m; print(m.version('mcp'), m.version('mcp-types'))"` prints `2.4.0 2.4.0`, and `make doctor` passes (Portage call-contract gate, ADR 0023).

## 2. Source and test adaptation

- [x] 2.1 Run `make check` and triage every failure against the 2.4.0 breaking-change list — compact JSON tool-result serialization, omitted generated schema titles, stricter Host/Origin validation (wildcard ports; duplicate Host → 421, duplicate Origin → 403), `-32603` for unexpected handler exceptions, HTTP 200 for 2026-07-28 handler errors — fixing `src/` and tests so observable contracts hold. Verification: `make check` passes (lint, format-check, typecheck, unit tests, doctor).
- [x] 2.2 Confirm no new `MCPDeprecationWarning` reaches project code paths (the project does not pass `dependencies=` to `MCPServer` — re-verified during triage). Verification: the test run emits no `MCPDeprecationWarning`.
- [x] 2.3 Review `tests/prompts/` for staleness against the changed result serialization (tool arguments and response contracts are otherwise unchanged; names stay valid). Verification: `tests/unit/test_prompt_coverage.py` passes and no prompt text asserts the old indented-JSON shape.

## 3. Gentoo overlay ebuilds

- [x] 3.1 Create `deployment/gentoo/dev-python/mcp-types/mcp-types-2.4.0.ebuild` by bumping the 2.3.0 ebuild, with RDEPEND mirroring the upstream 2.4.0 METADATA Requires-Dist, and regenerate the Manifest via `ebuild <ebuild> manifest` (docs/portage-api-traps.md trap 49: a missing or empty Manifest masks as corruption). Verification: the Manifest carries EBUILD and DIST entries for 2.4.0 with the sdist digests, and `ebuild <ebuild> manifest` completes without error.
- [x] 3.2 Create `deployment/gentoo/dev-python/mcp/mcp-2.4.0.ebuild`: mirror the upstream 2.4.0 METADATA Requires-Dist in full — re-check every floor (anyio, httpx2, jsonschema, pydantic, pyjwt, sse-starlette, starlette, uvicorn, …) against the 2.4.0 metadata rather than assuming the 2.3.0 set — pin `=dev-python/mcp-types-2.4.0`, keep `PYTHON_COMPAT`, `RESTRICT=test`, and the extras-not-packaged convention (the `skills` extra's pyyaml is intentionally not added in this change; the later skills change packages it). Regenerate the Manifest the same way. Verification: as in 3.1 for the mcp package; the RDEPEND pins match the 2.4.0 METADATA line for line.
- [x] 3.3 Raise the mcp floor in `deployment/gentoo/app-admin/mcp-gentoo/mcp-gentoo-9999.ebuild` to `>=dev-python/mcp-2.4[${PYTHON_USEDEP}]`. Verification: the ebuild parses (`ebuild <ebuild> manifest` completes), and grep shows the 2.4 floor with no stale `2.3` reference. The 2.3.0 ebuilds stay in the overlay (Portage resolves to the highest version).

## 4. Integration verification (QEMU)

- [x] 4.1 Verify the emerge installation path with the new overlay ebuilds. Verification: `make qemu_emerge` passes — layout, configuration bootstrap, service ordering, opt-in enablement per the gentoo-packaging spec.
- [x] 4.2 Run the full integration tier against the upgraded SDK. Verification: `make qemu_test` passes with `tests/integration` green (serialization and transport-security behavior confirmed against a real Gentoo host).
- [x] 4.3 Audit the locked dependency tree for known vulnerabilities. Verification: `make audit` reports no known vulnerabilities for `mcp` 2.4.0 / `mcp-types` 2.4.0 and their tree.

## Workflow follow-up

- Archive the change once review requirements are satisfied; the `push-and-pr` lifecycle action then commits, pushes `sheridan/upgrade-mcp-sdk`, and opens the PR — merging is human-only.
