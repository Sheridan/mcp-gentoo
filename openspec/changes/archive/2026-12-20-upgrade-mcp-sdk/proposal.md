# Proposal

## Why

The follow-up work — serving Agent Skills from this server over the
`io.modelcontextprotocol/skills` extension (SEP-2640) — needs the MCP Python
SDK 2.4.0, the first release that ships `mcp.extensions.skills` (released
2026-12-18). The server today runs SDK 2.3.0, whose `mcp_types` surface
carries no `skills/*` methods at all. Upgrading the SDK is the prerequisite
step that unblocks the skills work; this change is the upgrade itself, kept
standalone so the skills change stays free of SDK-migration risk.

## What Changes

- Bump the `mcp` dependency floor in `pyproject.toml` from `>=2.3,<3` to
  `>=2.4,<3` and re-lock (`uv.lock` moves to `mcp` 2.4.0 and
  `mcp-types` 2.4.0). The floor moves because the code and the packaging
  floor must agree: an install resolved against 2.3.x must not be possible
  once the project relies on 2.4.0 behavior.
- Adapt source and tests to the 2.4.0 breaking changes, preserving every
  observable contract the specs describe:
  - compact JSON serialization of non-string tool/resource/prompt text
    (no `indent=2`);
  - generated schema titles omitted (explicit `Field(title=...)` kept);
  - stricter Host/Origin validation (wildcard entries require a numeric
    port; duplicate Host → 421, duplicate Origin → 403);
  - error handling: unexpected handler exceptions answer `-32603`
    "Internal server error"; 2026-07-28 handler errors answer HTTP 200;
  - new `MCPDeprecationWarning` emissions (none expected: the project does
    not pass `dependencies=` to `MCPServer` — verified in `src/`).
- Gentoo overlay (`deployment/gentoo/`):
  - new `dev-python/mcp-2.4.0` ebuild: RDEPEND mirrors the upstream 2.4.0
    METADATA Requires-Dist, pinning `=dev-python/mcp-types-2.4.0` as the
    2.3.0 ebuild pins its counterpart; Manifest regenerated for the new
    sdist;
  - new `dev-python/mcp-types-2.4.0` ebuild + Manifest;
  - `app-admin/mcp-gentoo-9999.ebuild`: mcp floor raised to
    `>=dev-python/mcp-2.4`;
  - the 2.3.0 ebuilds stay in the overlay (standard practice; Portage
    resolves to the highest version).
- No spec-level behavior change: this is pure tooling. The upgrade must
  preserve the observable behavior every spec describes; test-level edits
  are confined to wire-format details (serialization whitespace, schema
  titles) and transport-security edge cases. If an implementation step
  reveals a spec-pinned behavior genuinely changing, that is a stop-and-
  revisit signal, not a silent spec edit.

## Capabilities

### New Capabilities

None — pure tooling; `skip_specs: true` is set in `.openspec.yaml`.

### Modified Capabilities

None.

## Impact

- **Dependencies**: `mcp` 2.3.0 → 2.4.0, `mcp-types` 2.3.0 → 2.4.0
  (exact pins mirror the SDK's own release coupling).
- **Code**: `src/` adaptations only where 2.4.0 changes break contracts the
  project relies on; no tool added, renamed, or removed — the README tools
  section and `tests/prompts/` are untouched.
- **Tests**: unit tests asserting tool-result text or generated schemas;
  integration tests asserting transport-security answers (401/421/403) and
  error codes.
- **Packaging** (affected convention): `deployment/gentoo/` overlay — two
  new ebuilds, two Manifests, one dependency floor.
- **Deployment** (affected convention): the emerge installation path is
  verified in the QEMU VM (`make qemu_emerge`); the venv floor
  (`requires-python >= 3.12`) is unaffected — 2.4.0 needs ≥ 3.11.
- **Unaffected conventions**: logging (ADR 0018), Portage access (ADR
  0001/0003), secrets (ADR 0033) — none touched.

## Environment constraints verified during exploration

- SDK 2.4.0 exists on PyPI, released 2026-12-18; requires Python ≥ 3.11,
  supports 3.15; the dev venv runs 3.14 (`--system-site-packages`).
- SDK 2.3.0 (current lock) carries no `skills/*` methods in `mcp_types`
  2.3.0 — verified by inspection of the installed package.
- The project's pin `mcp>=2.3,<3` already admits 2.4.0, so the lock update
  is a re-resolution, not a constraint fight.
- Target client: OpenCode v2.6.4 (built 2026-12-18) ships the Skills
  extension client side (`io.modelcontextprotocol/skills`, `skills/list`,
  `skills/get`, `directoryRead` present in the binary) and probes
  `server/discover` for the 2026-07-28 revision by default — the protocol
  revision both 2.3.0 and 2.4.0 speak.
- Git state at exploration: `master`, clean tree, HEAD equal to
  `origin/master`; work branch `sheridan/upgrade-mcp-sdk` cut from it.
