---
name: Release
description: 'Cut exactly one release of the Gentoo overlay — analyse the changes since the last tag, recommend and confirm the version increment, audit documentation completeness, land the release-prep PR, run the `make release` gate, tag `v<version>`, publish the GitHub release from the CHANGELOG section, and land the versioned-ebuild PR. Use when the operator asks to make a release — "делаем релиз", "создай релиз", "make a release", "выпустите релиз". One release per run; a batch prompt asks which version to release. Boundary: merging a PR ("смержи PR #N", "смерж PR #N", "merge PR #N") belongs to github-merge — a release is not a merge; CI/review triage ("CI упал", "проверь проверки PR") belongs to github-feedback.'
---

# Release

One natural-language trigger ("делаем релиз", "make a release") starts a
gated release workflow for exactly one version. The operator confirms at
every decision point — the version, the tag, each PR landing — and the
skill is the mechanic, not the judge (the role model ADR 0036 established
for `github-merge`). The skill is advertised by its frontmatter
`description` and loads on a matching prompt; it can also be force-loaded
by mentioning `@release`.

The load-bearing decisions live in `docs/adr/0040-release-process.md`
(ADR 0040): tag-first ordering — the Manifest-hash / Gentoo-tooling
constraint — and the gate-runner boundary: the Makefile verifies, the
skill mutates. The human-facing pointer is `docs/git-workflow.md`,
section "Releases".

The skill never merges autonomously: every PR lands through
`github-merge`, delegated by id and never restated, on an explicit
operator request. Nothing is ever pushed to `master` directly — branch
protection forbids it (ADR 0035/0036).

One release per run: a batch prompt («сделай все релизы») is out of
scope; if it names several versions, ask the operator which one to
release.

## Boundary

Anti-triggers — these do not load this skill:

- **"смержи PR #N" / "merge PR #N"** — merge ≠ release. PR landing
  belongs to `github-merge`; this skill only asks for merges, through it.
- **CI/review triage** — "CI упал", "проверь проверки PR", "github lint
  не прошёл" belong to `github-feedback`.
- **In-run gate answers** («да, версия верная», «тегируй») are handled
  by the already-loaded skill and never re-trigger it.

## Preconditions (hard stops)

Verify before any mutation; each failure is a report, not a question to
talk around:

```sh
git branch --show-current                            # must be master
git status --porcelain                               # clean tree
git fetch origin
git rev-list --left-right --count master...origin/master   # must be 0 0
gh auth status                                       # clean, repo scope
gh run list --branch master --limit 1                # CI green on master HEAD
test -w /dev/kvm                                     # KVM writable (require_kvm)
```

- Not on `master`, dirty tree, or master not up to date → stop and ask
  (sibling-gate convention: never auto-switch, never stash, never pull
  onto a dirty tree).
- Red CI on master → stop; offer `github-feedback` triage.
- No `/dev/kvm` → `qemu_test`/`qemu_emerge` hard-fail without it
  (`tests/qemu/common.sh`, `require_kvm`), and GitHub-hosted runners
  expose no KVM (ADR 0034), so the QEMU gates can only run on a
  KVM-capable dev host. A KVM-less host cannot run the full gate and
  must not proceed to the tag.

## 1. Analysis and version recommendation

Determine what changed since the last release and recommend the
increment — the analysis proposes with evidence, the operator decides:

```sh
git describe --tags --abbrev=0        # the last tag, if any
git log <last-tag>..HEAD              # the window since it
```

- **First release (no tag exists yet):** the window is the full history
  (`git log` from the repository start) plus all archived changes
  (`openspec/changes/archive/`), which already classify spec-level vs
  tooling work.
- Read the changes and the archived proposals; determine which of
  `major`/`minor`/`patch` to bump and why. No fixed 0.x mapping is
  imposed (breaking→minor in 0.x was rejected — the increment must be
  code-driven, not rule-driven); the recommendation carries its evidence:
  which commits/changes drove it.
- **Gate:** present the recommendation; the operator confirms or
  overrides the version. Never proceed on an unconfirmed version.

**First-release conventions** (fixed by ADR 0040): the first release is
`0.8.0` (bump from `0.1.0`); the tag carries the `v` prefix (`v0.8.0`);
the CHANGELOG's first entry summarises the whole history by capability
domain rather than as a chronological list of the archives; the
versioned ebuild is the documented default install path.

## 2. Documentation-completeness audit

A release must not tag code whose docs are stale. Audit the
documentation — `README.md`, `INSTALL.md`, the `docs/` tree, the ADRs —
against the release's changes (the window from section 1, plus the
archived proposals):

- Report gaps explicitly for operator review — the audit is a checklist,
  not a guarantee; `make doc --strict` (inside the gate) catches build
  breakage but not missing content.
- Fixes go **inside the release-prep PR** alongside the bump and
  CHANGELOG — one coherent "prepare release" commit, keeping the tag
  atomic. A separate doc-only PR was rejected: it splits one change
  across two PRs and leaves the tag pointing at a tree with stale docs.

## 3. Release-prep PR

On a fresh `<login>/release-<version>` branch (the `<login>/<slug>`
naming pattern from `docs/git-workflow.md`), one coherent commit:

1. **Version bump** in `src/mcp_gentoo/__init__.py` — the version is
   dynamic from that file; `uv.lock` does not pin the project version,
   so no re-lock is needed.
2. **`CHANGELOG.md`** — Keep a Changelog form; create the file if absent.
   The entry for the confirmed version summarises the release (first
   release: the whole history by capability domain). CHANGELOG.md is the
   single source: the GitHub release body in section 5 is its matching
   section — hand-written release notes were rejected (they drift from
   the file and leave no durable in-repo source).
3. **Doc fixes** from the section-2 audit.

Push, open the PR against `master`, then request the merge through
`github-merge` on the operator's explicit request — the skill never
merges autonomously and never restates its gates.

## 4. Gate: `make release`

After the release-prep PR is merged, return to master and run the
gate-runner:

```sh
git switch master && git pull --ff-only
make release
```

`make release` chains `check`, `audit`, `qemu_test`, `qemu_emerge`, `doc`
in order (ADR 0040) and is read-only — it verifies, never mutates. The
QEMU gates are slow (10–25 min on first boot; the golden image in `.qemu/`
makes steady-state runs faster); the operator sees progress and can
abort.

A gate failure here is fix-forward, never a tag of a failing tree (see
"Failure handling").

## 5. Tag and GitHub release

The tag is the only irreversible, public step — **gate: the operator
confirms the tag** before anything is pushed.

```sh
git tag v<version>                     # on master HEAD, v-prefix
git push origin v<version>
gh release create v<version> --notes-file <the CHANGELOG section>
```

The release notes are the CHANGELOG section for the version — the single
source (section 3), never a separate hand-written text. The versioned
ebuild does not exist yet at this point: tag-first ordering keeps the
tagged tree consistent (live ebuild + bumped version + changelog); the
ebuild lands in section 6, where the tarball hash is known.

## 6. Versioned-ebuild PR

The ebuild's `Manifest` needs the distfile hash, and the distfile —
GitHub's auto tarball for the tag — exists only after the tag push, so
this is a second PR by necessity (ADR 0040). On a fresh
`<login>/release-<version>-ebuild` branch:

1. **`deployment/gentoo/app-admin/mcp-gentoo/mcp-gentoo-<version>.ebuild`**:
   `SRC_URI` → the GitHub tag tarball; the fetch may need a short retry —
   the tarball can lag a moment after the push (never proceed on a 404
   after a reasonable wait). `KEYWORDS="~amd64 ~arm64"`, matching the
   dev-python ebuilds.
2. **Regenerate the `Manifest` in the QEMU VM** via `ebuild … manifest`
   (`make qemu_ssh`) — Gentoo tooling, absent on the dev host; the host
   never attempts it (see `docs/portage-api-traps.md`).
3. **`INSTALL.md`**: the versioned ebuild becomes the primary install
   path (`=app-admin/mcp-gentoo-<version> ~amd64`); `9999` is documented
   as opt-in bleeding-edge. Portage ranks `9999` above any release, so
   without this switch the docs would keep pointing hosts at the live
   ebuild and the release would silently lose.
4. **`tests/qemu/emerge.sh`**: update the fixture to accept and assert
   the versioned ebuild — `accept_keywords` pins `9999` today and the
   assertions hardcode `/usr/share/doc/mcp-gentoo-9999/…`. Without this,
   `qemu_emerge` would keep verifying `9999` and prove nothing about the
   release.
5. **Packaging gate, host-side**: run `make qemu_emerge` on the branch
   before requesting the merge — CI cannot run it (no KVM, ADR 0034), so
   the branch itself must carry the proof.

Then land the PR through `github-merge` on the operator's explicit
request, as in section 3.

## 7. Report

Report: the confirmed version, the release-prep PR, the gate results,
the tag and its commit, the GitHub release URL, the ebuild PR, and the
branch-side `qemu_emerge` result.

## Failure handling

- **Gate fails after the release-prep PR is merged, before the tag:**
  nothing public exists yet — fix forward. A follow-up PR repairs
  whatever broke the gate; never tag a failing tree.
- **A released version is later found bad:** rollback is
  `gh release delete v<version> --yes` plus `git push origin :refs/tags/v<version>`;
  the bump stays on `master` (it is only a version string) and the next
  release supersedes it. Never delete a tag or a release without an
  explicit operator request — the skill documents the rollback and waits.

The split is deliberate: everything before the tag is fix-forward,
everything after it is a deliberate rollback. The skill never
improvises destructive actions.