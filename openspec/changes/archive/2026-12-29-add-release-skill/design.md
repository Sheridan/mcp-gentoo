# Design

## Context

See proposal.md — Why. The constraints that shape the approach:

- The version is dynamic from `src/mcp_gentoo/__init__.py`; `uv.lock` does not
  pin it, so a bump needs no re-lock.
- The overlay (`deployment/gentoo/`) holds only the live ebuild
  `mcp-gentoo-9999` (`KEYWORDS=""`); versioned ebuilds exist only for the
  `dev-python` deps (`~amd64 ~arm64`).
- A `Manifest` line for a distfile carries BLAKE2B/SHA512 of that distfile, and
  `ebuild … manifest` (the only way to regenerate one — Gentoo tooling, absent
  on the dev host) needs the distfile present. The GitHub source tarball for a
  tag exists only once the tag is pushed, and can lag a moment after the push.
- CI runs `lint`/`typecheck`/`audit` only (ADR 0034); the integration suite is
  QEMU-only (ADR 0014); `make qemu_emerge` asserts the `gentoo-packaging`
  spec's observable behavior — but its fixture (`tests/qemu/emerge.sh`) today
  accepts and asserts only the live `9999` ebuild.
- `qemu_test`/`qemu_emerge` hard-fail without `/dev/kvm`
  (`tests/qemu/common.sh` `require_kvm`); GitHub-hosted runners expose no KVM
  (ADR 0034), so these gates run only on a KVM-capable dev host.
- `master` accepts work only through a PR (ADR 0035/0036); merging is done
  through the `github-merge` skill, never autonomously.
- The Makefile "holds no build logic, never deploys or mutates the host"
  (AGENTS.md); its `release` target is a placeholder awaiting this process.

## Goals / Non-Goals

**Goals:**

- A gated, repeatable release workflow driven by one project skill, producing a
  consistent artifact set per version.
- A `make release` gate-runner that verifies before the tag and never mutates.
- A documentation-completeness gate before the tag (operator-mandated).
- Human-facing discoverability of the process (a pointer in the pipeline docs).

**Non-Goals:**

- No PyPI publishing (Gentoo-only, ADR 0001); `dist/` stays local.
- No autonomous merging — the skill delegates PR landing to `github-merge`.
- No change to the MCP server's runtime behavior or to the `gentoo-packaging`
  requirements: the versioned ebuild is additive within their scope, and the
  INSTALL.md default switch keeps "Emerge-path documentation" true, so no spec
  delta arises.
- No new unit tests: the release path is verified by the QEMU gates
  (`qemu_emerge`), not by host-side unit tests (they would need real Portage).

## Decisions

### D1 — Pipeline shape: tag first, versioned ebuild after (option B)

Order: release-prep PR (bump + CHANGELOG + doc fixes) → gate-runner → tag
`v<version>` → GitHub release → versioned-ebuild PR.

**Why.** The ebuild's `Manifest` needs the distfile hash, and the distfile
(GitHub's auto tarball for the tag) exists only after the tag is pushed. A
single commit cannot therefore carry both the bump the tag points at and a
consistent versioned ebuild. Tag-first keeps every tagged tree consistent (live
ebuild + bumped version + changelog); the versioned ebuild lands in the next PR,
where the hash is known.

**The versioned ebuild becomes the documented default.** In portage version
ordering `9999 > 0.8.0`, and today's INSTALL.md tells hosts to accept
`=app-admin/mcp-gentoo-9999 **` — so the live ebuild outranks any release. The
ebuild PR therefore must: (a) update INSTALL.md so the versioned ebuild
(`=app-admin/mcp-gentoo-<version> ~amd64`) is the primary install path and
`9999` is documented as opt-in bleeding-edge; (b) update the QEMU fixture
`tests/qemu/emerge.sh` to accept and assert the versioned ebuild (its
accept_keywords pins `9999` and its assertions hardcode
`/usr/share/doc/mcp-gentoo-9999/…`), so host-side `make qemu_emerge` actually
exercises the release ebuild; and (c) regenerate the `Manifest` in the QEMU VM
via `ebuild … manifest`. Without (b), `qemu_emerge` would keep verifying
`9999` and prove nothing about the release.

**The packaging gate is host-side, not CI.** CI cannot run `qemu_emerge` (no
KVM, ADR 0034 — CI is lint/typecheck/audit only). The ebuild PR's packaging
gate is a host-side `make qemu_emerge` against the ebuild branch, run before
the merge is requested.

**Alternatives.**

- *A — one PR with the ebuild, Manifest patched after the tag.* Rejected: the
  tagged tree would carry an ebuild with no valid `DIST` line, so `emerge` of
  that exact version from the tag fails fetch verification.
- *C — locally built distfile (`uv build`), hash known upfront, uploaded as a
  release asset.* Rejected for now: the distfile is self-made, the sdist content
  must be verified to carry everything `dodoc` expects, and an uploaded asset
  diverges from GitHub's auto tarball. Kept as a fallback if the two-PR cost
  proves too high.
- *Keep the live ebuild as the primary path, versioned for pinning only.*
  Rejected: the release would silently lose to `9999` on hosts following the
  docs, and `qemu_emerge` would never verify the shipped ebuild.

### D2 — `make release` is a read-only gate-runner; mutations stay in the skill

`make release` is a single recipe invoking `$(MAKE) check`, `$(MAKE) audit`,
`$(MAKE) qemu_test`, `$(MAKE) qemu_emerge`, `$(MAKE) doc` in order, then stops.
Bump, tag, `gh release`, and PR creation are the skill's job. Recipe invocations
(not prerequisites) keep the chain strictly sequential regardless of `make -j`
and make `make -n release` deterministically print the five gates.

**Why.** Chaining existing verification targets is composition, not build logic
or mutation — consistent with AGENTS.md. The recipe itself adds no mutation
(chained targets keep their existing behavior: `install` creates `.venv`,
`audit` writes `trash/`). The placeholder explicitly says "replace this target",
and a release gate should exercise the full stack: the packaging path
(`qemu_emerge`) and — since a release edits documentation — the docs build
(`make doc`, mkdocs `--strict`), which catches broken links and mkdocstrings
errors cheaply (no VM). Content *completeness* remains the LLM audit (D3).

**Alternatives.**

- *Host-safe gates only (`check` + `audit`), VM gates separate.* Rejected: skips
  `qemu_emerge`, the one check that validates the ebuild path being changed.
- *A pointer to the skill, no Makefile target.* Rejected: leaves a dead
  placeholder and forfeits the "single entry point" opportunity.
- *Prerequisite-style chaining (`release: check audit …`).* Rejected:
  parallelises under `-j` (non-deterministic order) and `make -n` prints the
  leaf recipes, not the gate list.

### D3 — Documentation-completeness gate before the tag

The skill audits the documentation (README, INSTALL.md, the `docs/` tree, ADRs)
against the release's changes (`git log <last-tag>..HEAD` — or the full history
when no tag exists, see D4 — plus the archived proposals), reports gaps, and
fixes them **inside the release-prep PR** alongside the bump and CHANGELOG — one
coherent "prepare release" commit.

**Why.** Operator-mandated ("обязательно перед установкой тега"): a release must
not tag code whose docs are stale. This upholds the existing `gentoo-packaging`
"Emerge-path documentation" requirement without changing it. Folding fixes into
the release-prep PR keeps the tag atomic (no second doc-only PR).

**Alternatives.**

- *A separate documentation PR.* Rejected: splits one coherent change across two
  PRs and leaves the tag pointing at a tree with stale docs.
- *Treating it as a `make` target.* Rejected: completeness (content coverage) is
  an LLM audit, not a checkable target. `make doc` catches build breakage but
  not missing content.

### D4 — Version increment: LLM analyses and recommends, operator confirms

The skill reads `git log <last-tag>..HEAD` plus the archived change proposals
(which already classify spec-level vs tooling), determines which of
`major`/`minor`/`patch` to bump and why, and presents a recommendation. The
operator confirms at a gate. **First release (no tag exists yet):** the window
is the full history (`git log` from the repository start) plus all archived
changes; the operator's chosen 0.8.0 is the recommendation.

**Why.** The user wants the skill to "изучить код и определить, какую часть
следует инкрементировать". No fixed 0.x mapping (breaking→minor) is imposed:
the analysis proposes with evidence, the human decides — the mechanic-not-judge
role model already used by `github-merge`.

**Alternative.** A fixed semver rule (breaking→minor in 0.x). Rejected per the
operator's answer: the increment must be code-driven, not rule-driven.

### D5 — CHANGELOG.md is the single source; release notes are its section

`CHANGELOG.md` in Keep a Changelog form; the skill creates the file if absent.
The GitHub release body is the matching version section. The first entry (0.8.0)
summarises the whole history by capability domain (the 36 specs), not a
chronological list of the 79 archives.

**Why.** One source avoids drift between the file and the release notes; a
domain summary is readable where a 79-item list is not.

**Alternative.** Hand-written release notes per release. Rejected: they drift
from CHANGELOG.md and leave no durable in-repo source.

### D6 — Release artifacts land via PR; the skill delegates merging

The release-prep and ebuild commits go to `master` through PRs, merged by
`github-merge` (delegated by id, never restated). The skill never merges
autonomously.

**Why.** Branch protection (ADR 0035/0036) forbids direct merges; `github-merge`
already owns the merge mechanics and gates.

**Alternative.** Direct pushes to master for release commits. Rejected:
forbidden by branch protection and ADR 0035/0036.

### D7 — Skill boundary and triggers

Project skill `.opencode/skills/release/SKILL.md`, frontmatter `name: Release`
plus a `description` carrying the triggers. Triggers: "делаем релиз", "создай
релиз", "make a release". Anti-triggers: "смержи PR #N" → `github-merge`
(merge ≠ release); CI/review triage → `github-feedback`. One release per run; a
batch prompt asks which version to release.

**Why.** Mirrors the boundary discipline of the existing github-* skills so the
three never collide.

**Alternative.** One combined merge-and-release skill. Rejected: blurs the
merge ≠ release boundary and collides with github-merge's triggers.

### D8 — Record the load-bearing decisions in ADR 0040

A short `docs/adr/0040-release-process.md` captures D1 (tag-first ordering,
driven by the Manifest-hash constraint) and D2 (gate-runner boundary), with the
evidence and alternatives. Per the design rule, load-bearing architecture
decisions get an ADR.

### D9 — Failure handling and release rollback

- **Gate fails after the release-prep PR is merged, before the tag:** nothing
  public exists yet, so fix forward — a follow-up PR repairs whatever broke the
  gate; never tag a failing tree.
- **A released version is later found bad:** rollback is `gh release delete
  v<version> --yes` plus `git push origin :refs/tags/v<version>`; the bump stays on
  `master` (it is only a version string) and the next release supersedes it. The
  skill documents this and never deletes a tag or release without an explicit
  operator request.

**Why.** The tag is the only irreversible, public step: everything before it is
fix-forward, everything after it is a deliberate rollback. Splitting the two
keeps the skill from improvising destructive actions.

### D10 — Human-facing discoverability and ADR 0026 hygiene

Add a short release pointer to `docs/git-workflow.md` (the human-facing pipeline
page — today it never mentions releases) and a row to the AGENTS.md pointer
table, so the process is discoverable beyond the skill's triggers and ADR 0040.
Amend ADR 0026's now-false parenthetical ("`make release` is still a
placeholder", lines 26–27) to a forward reference to ADR 0040, and note that the
"Live ebuild first" framing is superseded by versioned-as-default.

**Why.** Operator-approved scope (discoverability). ADR 0026 describes mutable
state that this change falsifies; the operator prefers amending it over leaving
a contradicting note in a live ADR.

## Release artifacts (conventions fixed by D1/D6)

- Version bump in `src/mcp_gentoo/__init__.py` (no re-lock needed).
- `CHANGELOG.md` (created if absent) — a Keep a Changelog entry.
- `deployment/gentoo/app-admin/mcp-gentoo/mcp-gentoo-<version>.ebuild`:
  `SRC_URI` → the GitHub tag tarball (the fetch may need a short retry right
  after the tag push); `KEYWORDS="~amd64 ~arm64"` (matching the dev-python
  ebuilds); `Manifest` regenerated in the QEMU VM via `ebuild … manifest`.
- INSTALL.md: the versioned ebuild becomes the primary install path
  (`=app-admin/mcp-gentoo-<version> ~amd64`); `9999` is documented as opt-in
  bleeding-edge.
- `tests/qemu/emerge.sh`: the fixture accepts and asserts the versioned ebuild
  (the new default), so host-side `make qemu_emerge` verifies the release.
- Git tag `v<version>` on master HEAD; GitHub release whose notes are the
  CHANGELOG section.

## Risks / Trade-offs

- [Versioned ebuild lands after the tag, so a window exists with only the live
  ebuild] → CI verifies lint/type/audit only; the packaging gate is a host-side
  `make qemu_emerge` against the ebuild branch (with the updated fixture
  accepting the versioned ebuild) run before the merge. The window is short and
  the live ebuild keeps `emerge` working throughout.
- [The gate chain hard-fails without KVM] → the skill's preconditions check
  `/dev/kvm` availability; a KVM-less host cannot run the full gate and must not
  proceed to the tag.
- [`qemu_test`/`qemu_emerge` are slow (10–25 min on first boot)] → the golden
  image in `.qemu/` is durable, so steady-state runs are faster; the operator
  sees progress and can abort. The cost is inherent to a thorough release.
- [The GitHub tag tarball can lag a moment after the push] → the Manifest step
  retries the tarball fetch and never proceeds on a 404 after a reasonable wait.
- [The LLM version recommendation can be wrong] → the operator confirms at the
  gate, and the recommendation carries its evidence (which commits/changes
  drove it).
- [The documentation audit can miss a gap] → it reports gaps explicitly for
  operator review; `make doc --strict` catches build breakage. The gate is a
  checklist, not a guarantee.
- [Manifest regeneration needs the QEMU VM] → the ebuild step runs
  `ebuild … manifest` in the VM (`make qemu_ssh`) and verifies with
  `qemu_emerge`; the host never attempts it.
- [Scope creep into merging] → D6/D7 delegate to `github-merge`; the release
  skill never merges and never restates its gates.

## Migration Plan

This change adds tooling only; there is no data migration. Rollout: merge the
skill + the `make release` target + the doc pointers. The first release (0.8.0)
is the first run. Change rollback: revert the Makefile target, delete the skill,
and revert the doc/ADR edits — the change itself creates no durable state
(release artifacts are produced only when the skill runs). Rollback of a bad
*released version* is D9.

## Open Questions

- Exact wording/scope of ADR 0040 (D8) — to be finalised when written.