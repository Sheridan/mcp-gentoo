# 0040. The release process: tag first, the gate-runner verifies

The project ships as a Gentoo overlay but had no defined release process: the
Makefile `release` target was a placeholder, the repository carried no git tag
and no GitHub release, there was no CHANGELOG, and the overlay held only the
live ebuild (`mcp-gentoo-9999`). As the first formal release approaches, the
`add-release-skill` change replaces the placeholder with a gated workflow
driven by the release skill (`.opencode/skills/release/SKILL.md`). This ADR
records the two load-bearing decisions; the workflow's mechanics — triggers,
gates, version-increment analysis — live in the skill.

What this commits to:

- **Tag first, versioned ebuild after.** The order is: release-prep PR
  (version bump + CHANGELOG + doc fixes) → gate-runner → tag `v<version>` →
  GitHub release → versioned-ebuild PR. The evidence is the Gentoo tooling
  chain: an ebuild's `Manifest` line for a distfile carries that distfile's
  BLAKE2B/SHA512; the distfile is GitHub's auto tarball for the tag; the
  tarball exists only once the tag is pushed, and can lag a moment after.
  A single commit therefore cannot carry both the bump the tag points at and
  a consistent versioned ebuild. Tag-first keeps every tagged tree consistent
  (live ebuild + bumped version + changelog); the versioned ebuild lands in
  the next PR, where the hash is known. The versioned ebuild becomes the
  documented default install path — portage ranks `9999` above any release,
  so INSTALL.md switches to `=app-admin/mcp-gentoo-<version> ~amd64` with
  `9999` kept as opt-in bleeding-edge, and the QEMU fixture
  (`tests/qemu/emerge.sh`) is updated to accept and assert the versioned
  ebuild, so `make qemu_emerge` verifies the shipped package and not just the
  live one. The packaging gate is host-side, not CI: CI cannot run
  `qemu_emerge` (no KVM, ADR 0034), so the ebuild PR is gated by a host-side
  `make qemu_emerge` against the ebuild branch before the merge is requested.
- **The gate-runner boundary: the Makefile verifies, the skill mutates.**
  `make release` is a single recipe invoking `$(MAKE) check`, `$(MAKE) audit`,
  `$(MAKE) qemu_test`, `$(MAKE) qemu_emerge`, `$(MAKE) doc` in order, then
  stops. Recipe invocations rather than prerequisites keep the chain strictly
  sequential regardless of `make -j` and make `make -n release` print the
  five gates deterministically. The recipe adds no mutation of its own —
  chaining existing verification targets is composition, not build logic,
  consistent with the Makefile's charter (no build logic, never deploys or
  mutates the host; AGENTS.md). All mutations — the version bump, the tag,
  `gh release`, the ebuild PR — are the skill's job, under operator gates;
  the skill never merges autonomously (ADR 0036). The gate exercises the
  full stack: the packaging path (`qemu_emerge`) and, since a release edits
  documentation, the docs build (`make doc`, mkdocs `--strict`). Content
  *completeness* remains a separate LLM audit in the skill, before the tag.

Conventions fixed by the first decision: the `v<version>` tag sits on master
HEAD; `CHANGELOG.md` (Keep a Changelog form, created by the skill if absent)
is the single source for the GitHub release notes — the release body is its
matching section; the versioned ebuild carries `KEYWORDS="~amd64 ~arm64"`
(matching the dev-python ebuilds) and its `Manifest` is regenerated in the
QEMU VM via `ebuild … manifest` — Gentoo tooling is absent on the dev host.
PyPI publishing is out of scope: the project is Gentoo-only (ADR 0001) and
`dist/` stays local build output.

Rejected alternatives:

- **One PR with the versioned ebuild, `Manifest` patched after the tag** —
  the tagged tree would carry an ebuild with no valid `DIST` line, so
  `emerge` of that exact version from the tag fails fetch verification.
- **A locally built distfile (`uv build`), hash known upfront, uploaded as a
  release asset** — the distfile is self-made, its content must be verified
  to carry everything `dodoc` expects, and an uploaded asset diverges from
  GitHub's auto tarball. Kept as a fallback if the two-PR cost proves too
  high.
- **Keeping the live ebuild as the primary path, versioned for pinning
  only** — the release would silently lose to `9999` on hosts following the
  docs, and `qemu_emerge` would never verify the shipped ebuild.
- **Host-safe gates only (`check` + `audit`), VM gates separate** — skips
  `qemu_emerge`, the one check that validates the ebuild path being changed.
- **A pointer to the skill, no Makefile target** — leaves a dead placeholder
  and forfeits the "single entry point" opportunity.
- **Prerequisite-style chaining (`release: check audit …`)** — parallelises
  under `-j` (non-deterministic order) and `make -n` prints the leaf
  recipes, not the gate list.