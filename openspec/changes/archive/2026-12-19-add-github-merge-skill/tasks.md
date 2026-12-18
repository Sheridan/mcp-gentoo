# Tasks

## 1. The skill

- [x] 1.1 Create `.opencode/skills/github-merge/SKILL.md` per design
      decisions 2–7: frontmatter `description` carrying the full RU+EN
      trigger set, mode modifiers («без вопросов» / «just merge» / «without
      questions» / «merge blindly»), "One PR per run", and the Boundary
      section (approve / review-only / LGTM / close / bare "merge it" /
      no-PR merges); body covering the seven pipeline steps (validate →
      review → diff-report gate → CI state → conflicts → merge → verify),
      the no-questions semantics, the CI red/pending policy, and the
      triviality criterion with the specs-escalate default. Verification:
      the file exists with valid frontmatter; every design decision 3–7 has
      a corresponding section; `@github-merge` force-loads in a fresh
      session (the skill appears in the inventory).
- [x] 1.2 Edit `.opencode/skills/github-feedback/SKILL.md` boundary per
      design decision 8: merge requests belong to `github-merge`; the
      `gh pr merge <N>` Dependabot side-effect line delegates to that skill
      (still gated by the operator answer). Verification: the diff shows
      both edits; no github-feedback text left claiming merge requests or
      un-gated merges.

## 2. ADR and docs alignment

- [x] 2.1 Add `docs/adr/0036-agent-assisted-merging.md` (name per the
      existing kebab-case convention): the reframe ("never autonomous", not
      "never"), the merge-commit method with alternatives (squash — the
      observed #15/#16 pattern; rebase — rejected by ADR 0035), and the
      gate summary; reference ADR 0035. Add the nav entry in `mkdocs.yml`
      after 0035 (`- "0036 — …": adr/0036-agent-assisted-merging.md`).
      Verification: `make doc` builds clean with no "not in nav" warning
      for 0036.
- [x] 2.2 Update `docs/git-workflow.md` per design decision 8: qualify
      "The agent never merges" to "merging is never autonomous — only on
      explicit operator request through `github-merge`, under its gates";
      mention the skill path in pipeline step 5 (Integration).
      Verification: no unqualified "never merges" / "human-only" statement
      remains that contradicts the skill; manual review against design
      decision 8.
- [x] 2.3 Update the `context` block in `openspec/config.yaml` with the
      same qualification; leave the `push-and-pr` lifecycle instructions
      untouched (separate truth: no merging at archive time). Verification:
      the context wording matches git-workflow.md; `openspec list --json`
      succeeds (YAML parses); the diff is confined to the context block.

## 3. Integration checks

- [x] 3.1 Consistency sweep: grep the repo for "never merges",
      "human-only", and "agent never"; confirm every remaining occurrence
      is either qualified (docs/config after tasks 2.2–2.3) or intentional
      (push-and-pr lifecycle). Verification: the grep output shows only
      qualified or intentional occurrences.
- [x] 3.2 Run `make check` (the change is docs/skill-only; no code paths
      are touched). Verification: exits green.

## Workflow follow-up

- Archive the change after the operator's review — the `push-and-pr`
  lifecycle commits the work, pushes `sheridan/add-github-merge-skill`, and
  opens the PR against master (body from proposal.md).
- First live trial (dogfooding, precedent: `add-git-branch-workflow`
  bootstrapped the workflow this way): run the new skill on this change's
  own PR — «смержи пиар #N» — and verify the full gated flow end to end:
  review → diff-report gate → merge commit on master → post-merge
  verification; the head branch auto-deletes.
- Verify the archived result under `openspec/changes/archive/` and the
  merged PR state.