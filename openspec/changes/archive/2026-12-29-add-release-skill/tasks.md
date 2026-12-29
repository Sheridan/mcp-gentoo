# Tasks

## 1. Makefile gate-runner

- [x] 1.1 Replace the `release` placeholder with a read-only gate-runner: one
      recipe invoking `$(MAKE) check`, `$(MAKE) audit`, `$(MAKE) qemu_test`,
      `$(MAKE) qemu_emerge`, `$(MAKE) doc` in order (recipe invocations, not
      prerequisites — keeps the chain sequential under `-j` and `make -n`
      deterministic); the recipe itself adds no mutation (chained targets keep
      their existing behavior). Verification: `make -n release` prints the five
      `$(MAKE)` invocations in order; the placeholder is gone
      (`grep -n "release process is not defined" Makefile` returns nothing);
      `make check` exits 0.

## 2. ADR and docs

- [x] 2.1 Write `docs/adr/0040-release-process.md` recording the two
      load-bearing decisions — tag-first ordering (the Manifest-hash / Gentoo-
      tooling constraint, design D1) and the gate-runner boundary (the Makefile
      verifies, the skill mutates, design D2) — each with evidence and the
      alternatives rejected, in the existing ADR style (short, numbered,
      English). Verification: the file exists and covers both decisions; the
      design.md D8 reference resolves to it.
- [x] 2.2 Add ADR 0040 to the mkdocs nav (append
      `"0040 — the release process": adr/0040-release-process.md` to the ADR
      list). Verification: `grep -c 0040 mkdocs.yml` is > 0 (mkdocs reports a
      missing nav entry at INFO, not WARNING, so `--strict` alone would not
      catch it), and `make doc` exits 0.
- [x] 2.3 Amend ADR 0026's stale parenthetical ("`make release` is still
      a placeholder", lines 26–27) to a forward reference to ADR 0040, and note
      that the "Live ebuild first" framing is superseded by versioned-as-default
      (design D10). Verification: inspecting lines 25–28 of
      `docs/adr/0026-gentoo-packaging.md` shows `make release` no longer
      described as a placeholder; `make doc` exits 0.
- [x] 2.4 Add human-facing release pointers: a short section in
      `docs/git-workflow.md` (the human-facing pipeline page, which never
      mentions releases today) and a row in the AGENTS.md pointer table
      (design D10). Verification: `grep -in release docs/git-workflow.md` and
      `grep -in release AGENTS.md` both match; `make doc` exits 0.

## 3. The release skill

- [x] 3.1 Write `.opencode/skills/release/SKILL.md` (auto-discovered; no
      registration needed), frontmatter `name: Release` + a `description`
      carrying the triggers "делаем релиз", "создай релиз", "make a release" and
      the anti-triggers pointing to github-merge ("смержи PR #N") and
      github-feedback (CI triage). The body mirrors design D1–D10 as a gated
      workflow: preconditions (master, clean tree, up-to-date, CI green, `gh`
      auth, and `/dev/kvm` available) → analysis (`git log <last-tag>..HEAD`, or
      the full history + all archives when no tag exists) with a version-
      increment recommendation and an operator-confirm gate →
      documentation-completeness audit → release-prep PR (version bump + create
      `CHANGELOG.md` if absent + its entry + doc fixes) landed via github-merge
      → `make release` gate → `v<version>` tag on master HEAD → GitHub release
      whose notes are the CHANGELOG section → versioned-ebuild PR (`SRC_URI` →
      the tag tarball with a retry on lag; `KEYWORDS="~amd64 ~arm64"`; Manifest
      regenerated in the QEMU VM; INSTALL.md versioned-as-default / 9999
      opt-in bleeding-edge; `tests/qemu/emerge.sh` fixture updated to accept and
      assert the versioned ebuild; a host-side `make qemu_emerge` on the branch
      before requesting the merge) → report; plus the D9 failure handling
      (fix-forward before the tag, rollback after) and the rule that the skill
      never merges autonomously. Verification: manual review against design.md —
      every decision D1–D10 is reflected, triggers and anti-triggers are present,
      the preconditions include KVM, and no step merges or mutates the host
      outside an operator-confirmed gate.

## 4. Integration

- [x] 4.1 Cross-artifact consistency: the skill's `make release` invocation
      resolves to the group-1 target; the skill's ADR 0040 citation resolves;
      the first-release conventions (0.8.0, domain-summary CHANGELOG, `v`-prefix
      tag, versioned-as-default) are stated in the skill. Verification:
      `make -n release` succeeds and `grep -c "make release"
      .opencode/skills/release/SKILL.md` is > 0; `test -f
      docs/adr/0040-release-process.md` and `grep -c 0040 mkdocs.yml` is > 0;
      and no stale placeholder mention survives in the living docs
      (`grep -rn "release process is not defined" Makefile docs/ README.md
      INSTALL.md AGENTS.md .opencode/` returns nothing — scoped to the paths
      that never quote the sentinel, so the check cannot self-match).

## Workflow follow-up

- After this change is merged, run the first release (0.8.0) through the new
  skill — the first invocation exercises the workflow end to end (bump
  0.1.0 → 0.8.0, domain-summary CHANGELOG, gate, `v0.8.0` tag, GitHub release,
  versioned-ebuild PR with the fixture + INSTALL.md updates).
- Archive the change once the project's review requirements are satisfied.