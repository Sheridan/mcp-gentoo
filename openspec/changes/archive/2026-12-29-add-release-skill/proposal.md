# Proposal

## Why

The project ships as a Gentoo overlay but has no defined release process: the
Makefile `release` target is a placeholder that fails with "the release process
is not defined", the repository carries no git tag and no GitHub release, there
is no CHANGELOG, and the overlay holds only the live ebuild
(`mcp-gentoo-9999`). As the project approaches its first formal release (0.8.0)
a repeatable, gated process is needed so every version produces a consistent
set of artifacts — bumped version, changelog, versioned ebuild with a valid
Manifest, git tag, GitHub release — each verified before the tag is cut.

## What Changes

- **Add a project skill** `.opencode/skills/release/SKILL.md` (triggers:
  "делаем релиз", "создай релиз", "make a release"). It orchestrates a gated
  release workflow: analyse changes → recommend the version increment → audit
  documentation completeness → release-prep PR (version bump + CHANGELOG + doc
  fixes) → gate run → tag → GitHub release → versioned-ebuild PR. The skill is
  the mechanic, not the judge: the operator confirms the version and the tag at
  each gate.
- **Replace the `make release` placeholder with a gate-runner**: it chains the
  existing verification targets (`check`, `audit`, `qemu_test`, `qemu_emerge`,
  `doc`) and stops there. All mutations (bump, tag, `gh release`, ebuild PR)
  stay on the skill side. This is composition of existing targets, not build
  logic; the Makefile still never mutates the host.
- **Establish the release conventions**: `v<version>` tag on master HEAD;
  `CHANGELOG.md` (created by the skill if absent) in Keep a Changelog form as
  the single source for the GitHub release notes; the versioned ebuild
  `mcp-gentoo-<version>.ebuild` (`~amd64 ~arm64`, Manifest regenerated in the
  QEMU VM) becomes the **documented default** install path — INSTALL.md switches
  from `9999` to the versioned ebuild (`9999` stays opt-in bleeding-edge) and
  the `tests/qemu/emerge.sh` fixture is updated to verify it, since portage
  ranks `9999` above any release; a documentation-completeness gate before the
  tag; PyPI explicitly out of scope (Gentoo-only, ADR 0001).
- **Make the process human-discoverable**: a short release pointer in
  `docs/git-workflow.md` and a row in the AGENTS.md pointer table, and amend
  ADR 0026's now-false "make release is still a placeholder" parenthetical.
- **First release is 0.8.0**: bump from `0.1.0`; the first CHANGELOG entry
  summarises the whole history by capability domain rather than as a
  chronological list of the 79 archived changes.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

None. The release process produces a versioned ebuild inside the existing
`gentoo-packaging` capability's scope but changes none of its requirements: the
overlay already resolves through the live ebuild, the versioned ebuild is
additive, and both the documentation-completeness gate and the INSTALL.md
switch to versioned-as-default uphold — not alter — the "Emerge-path
documentation" requirement.

**skip_specs: true** — this change is pure development tooling (a skill, a
Makefile target, and the release workflow). It changes no spec-level behaviour
of the MCP server or of the packaging capability, consistent with the project's
other tooling skills (github-merge, github-issue, github-feedback), which also
ship without specs.

## Impact

- **New**: `.opencode/skills/release/SKILL.md` and
  `docs/adr/0040-release-process.md`.
- **Modified**: `Makefile` (`release` placeholder → read-only gate-runner);
  `docs/git-workflow.md` + `AGENTS.md` (human-facing release pointers);
  `docs/adr/0026-gentoo-packaging.md` (amend the stale placeholder
  parenthetical).
- **Release artifacts** (produced by running the skill, not by this change
  itself): `src/mcp_gentoo/__init__.py` version bump; `CHANGELOG.md` (created if
  absent); `deployment/gentoo/app-admin/mcp-gentoo/mcp-gentoo-<version>.ebuild`
  + `Manifest`; the INSTALL.md versioned-as-default switch; the
  `tests/qemu/emerge.sh` fixture update; git tag `v<version>`; GitHub release.
- **Affected conventions**: packaging (versioned ebuild, Manifest), docs
  (completeness gate), deployment (release artifacts). Logging, Portage access,
  and secrets are untouched.
- **Environment constraints (verified during exploration, not assumed)**:
  - Manifest regeneration needs the Gentoo tooling (`ebuild … manifest`, see
    `docs/portage-api-traps.md`) — available only inside the QEMU VM, never on
    the development host.
  - CI runs `lint`, `typecheck`, `audit` only (ADR 0034); the unit suite is
    host-side; the integration suite is QEMU-only (ADR 0014).
  - `master` accepts work only through a pull request (ADR 0035/0036), so the
    release-prep and ebuild commits land via `github-merge`.
  - The version is dynamic from `src/mcp_gentoo/__init__.py`; `uv.lock` does not
    pin the project version, so a bump needs no re-lock.
  - No git tag and no GitHub release exist yet; `dist/` is untracked local build
    output.