# Design

## Context

See proposal.md — Why. The constraints that shape the approach:

- `master` is protected: required status check `Check`, `enforce_admins:
  true`, `required_approving_review_count: 0`, `delete_branch_on_merge: true`
  (verified via `gh api`). A red or pending CI physically blocks the merge;
  approvals are not part of this repo's model.
- ADR 0035 / docs/git-workflow.md own the pipeline and the conflict model
  (merge, never rebase; conflicts resolved exactly once, at PR time). This
  change extends the pipeline's integration step; it must not contradict
  0035.
- Sibling skills `github-issue` and `github-feedback`
  (`.opencode/skills/`) establish the house style: frontmatter description as
  the load advertisement (English + Russian trigger examples + "one target
  per run" + explicit Boundary section), read-only phase first, operator gate
  before every side effect, "never auto-decide", delegation to other skills
  by id.
- The skill description is matched semantically by the model, not by exact
  phrase match — this shapes how triggers are listed (canonical high-signal
  forms, not exhaustive idioms).

## Goals / Non-Goals

**Goals:**

- A gated merge path: agent executes the mechanics, operator owns every
  decision (diff review, complex conflicts, CI interpretation).
- Docs/config/config-adjacent artifacts tell one consistent story about
  merging after this change (ADR 0036 + edits to git-workflow.md,
  config.yaml, github-feedback boundary).

**Non-Goals:**

- Batch merges ("смержи все открытые PR") — one PR per run, sibling
  convention; several named → ask which one.
- Merging without a PR, other repositories, merge queues, changes to branch
  protection.
- Unprompted or scheduled auto-merge — the skill runs only on an explicit
  request; `--auto` is used only as the pending-CI behavior inside a run.
- Dependabot policy changes — Dependabot PRs are merged like any other, but
  only on explicit request.

## Decisions

### 1. Merge method: merge commit

`gh pr merge <N> --merge`, GitHub's default subject ("Merge pull request #N
from …" — contains the PR number; no custom subject).

- **Why**: operator's choice. Keeps branch topology in master's history and
  keeps conflict resolutions visible as a merge commit on master — aligned
  with ADR 0035's merge-not-rebase philosophy.
- **Alternatives**: squash — matches the observed history of PRs #15/#16
  (single-parent commits, `(#N)` subject suffix) but collapses the branch and
  hides conflict resolutions from master; rebase-merge — rejected by ADR 0035
  (rewrites an open PR's history, forces a push).
- **Consequence, accepted**: master's history shape changes relative to
  #15/#16. Recorded in ADR 0036.

### 2. Skill structure follows the sibling conventions

`.opencode/skills/github-merge/SKILL.md`, force-loadable via `@github-merge`.

- Frontmatter `description` carries: one-line purpose, the trigger phrase set
  (EN + RU), "One PR per run", the "no questions" semantics, and the Boundary
  section (see decision 6).
- Body sections mirror the siblings: fetch/validate (read-only) → review
  (read-only) → operator gate → CI state → conflicts → merge → verify.
- Delegation by id: CI/review triage → `github-feedback`; no openspec
  delegation (merging is not planning).

### 3. Pipeline shape and validation

1. **Fetch/validate**: resolve repo from `git remote get-url origin` (never
   assume); `gh auth status`; PR exists, state OPEN, `baseRefName == master`,
   not draft, not already merged. If `<N>` resolves to an issue, report "not
   a PR" and stop. Dirty working tree → stop and ask (the conflict phase
   needs checkouts; never auto-switch, sibling gate convention).
2. **Review (read-only)**: `gh pr view <N> --json` (title, author,
   headRefName, mergeable, mergeStateStatus, reviews), `gh pr diff`,
   `gh pr checks`.
3. **Diff-report gate**: summarize what the PR changes (files, diffstat,
   substance), CI state, review comments; offer merge / stop. Skipped only in
   "no questions" mode (decision 4).
4. **CI state**: red → hard stop (decision 5); pending → mode split.
5. **Conflicts**: per decisions 5–6 below; CLEAN → straight to merge.
6. **Merge**: `gh pr merge <N> --merge` (or `--auto` when queued); on
   failure (protection, race, 405) stop and report — never force, never
   retry-loop.
7. **Verify**: `git switch master`, `git pull --ff-only`, confirm the merge
   commit landed, report PR URL + merge commit; the head branch is deleted
   automatically (`delete_branch_on_merge: true`).

### 4. "No questions" mode skips only the diff-report gate

Triggered by modifiers on the same request: «без вопросов», «just merge»,
«without questions», «no questions», «merge blindly».

- **Why**: the mode's purpose is "don't narrate at me", not "bypass safety".
  Hard stops remain in every mode: red CI, complex conflicts, draft PR,
  non-PR target, foreign base, dirty tree.
- **Alternative**: full autonomy (resolve complex conflicts too, merge
  through) — rejected: silent semantic merges are exactly the failure the
  workflow exists to prevent.

### 5. CI policy: red is physics, pending is a mode split

- **Red**: hard stop in every mode. Branch protection (`Check` required,
  `enforce_admins: true`) makes the merge impossible regardless of mode; the
  skill reports and offers `github-feedback` triage. This is a report, not a
  question.
- **Pending, normal mode**: ask — wait (suggested default; CI runs in
  minutes, `gh pr checks --watch`) / `gh pr merge --auto` / abort.
- **Pending, "no questions" mode**: `gh pr merge --auto` — GitHub merges
  when green; report "queued" with the PR URL and exit. This is the honest
  expression of "don't ask me": the decision is delegated to GitHub's own
  queue, not skipped.
- **After a conflict resolution + push**, CI re-runs on the new head; the
  same pending/red logic applies to the new head, never to the stale run.
- **Alternatives**: always-wait (blocks the session for minutes, still
  returns to the operator on overrun); always-ask (contradicts the mode).

### 6. Conflict policy: rule-determined triviality, specs/prose escalate

Mechanics: `gh pr checkout <N>`, then `git merge origin/master` into the PR
branch — never rebase (ADR 0035). Resolution commit on the PR branch,
`make check`, push (never force). The merge commit stays visible in the PR
(and, via the merge-commit method, in master).

A conflict is **trivial** only when both hold:

1. a rule determines the resolution — keep-both for disjoint additions
   (separate hunks, separate list entries, README tools rows), or
   newer-version-wins + `uv lock` regeneration for version conflicts;
2. the result is verified by `make check` (plus regeneration where
   applicable).

Everything else is **complex**: the same function/block edited on both
sides; deletion vs modification; prose (docs, ADRs, `openspec/specs/`); any
keep-both that could be semantically wrong. Complex → show both sides plus
the agent's reading of each side's intent, ask the operator.

- **Why specs escalate by default**: requirement text is semantic; two
  changes touching the same capability's requirements can contradict while
  remaining syntactically mergeable. Spec conflicts will be frequent in this
  repo (every change syncs specs), but a 30-second operator look beats a
  silent wrong merge. **Alternative considered**: keep-both for separate
  requirement blocks as trivial — rejected for that risk.
- **Dependabot version conflicts**: newer-version-wins + `uv lock`; the gate
  additionally reports staleness ("master already has ≥ this version — the
  merge is near-empty; proceed?").
- **Safety net**: after any trivial resolution, `make check` must pass; red
  → the resolution was wrong → reclassify as complex and escalate with the
  failed attempt as evidence.

### 7. Trigger design: canonical forms + explicit boundaries

Description lists canonical high-signal forms per language (semantic
matching covers near-variants): EN — merge/land/ship/get merged/push
through/integrate PR #N, auto-merge, merge when green; RU — смержи/смерж PR,
смержи/смерж пиар, вмержи, принми, слей, замержь, «сделай мерж», «смержи
когда позеленеет». "land" is deliberate: the repo's own docs use it ("Work
lands on master only through pull requests").

Boundaries (anti-triggers) are stated in the description, sibling style:

- approve ≠ merge — approvals are disabled in this repo
  (`required_approving_review_count: 0`), "approve" has no mechanics here;
- review/look-at-a-PR is not this skill; CI/review triage → `github-feedback`;
- close ≠ merge;
- merging without a PR → out of scope (the workflow requires a PR);
- bare "merge it" cold, without a number, is ambiguous → not a trigger;
  in-session gate answers ("да, мержи", "merge it") are handled by the
  already-loaded skill and never need to re-trigger it.

### 8. Docs reframe: "never autonomous", not "never" (ADR 0036)

The load-bearing decision gets ADR 0036 (next number after 0035):
agent-assisted merging under operator gates.

- Old absolute wording — "The agent never merges" (git-workflow.md),
  "merging is human-only" (config.yaml context) — is qualified to: merging
  is never autonomous; it happens only on an explicit operator request
  through `github-merge`, under its gates. The human still owns every merge;
  the skill is the mechanic, not the judge.
- The `push-and-pr` lifecycle action's "never merge at archive time" stays
  verbatim: it is a separate truth (don't merge right after opening a PR),
  not a contradiction.
- `github-feedback` boundary edit: its `gh pr merge <N>` Dependabot
  side-effect line delegates to `github-merge` (still gated by the operator
  answer); merge requests load `github-merge` instead.

## Risks / Trade-offs

- [Subtly wrong "trivial" conflict resolution reaches master] → `make check`
  gate before push; resolution visible as a merge commit in the PR and on
  master; post-merge report names every resolution; revert is one
  `git revert` away.
- [Master moves between the review and the merge] → GitHub recomputes
  mergeability at merge time; the merge-commit method tolerates master
  moving (no "require branches up to date" — deliberate, ADR 0035); a 405
  from `gh pr merge` → stop and report, re-check `mergeable`.
- ["No questions" + `--auto`: no in-session confirmation of the merge] →
  "queued" report carries the PR URL; GitHub posts the merge result; branch
  auto-deletes. The operator chose the delegation explicitly.
- [History-shape change (merge commits vs the #15/#16 squash pattern)] →
  deliberate operator choice; recorded in ADR 0036 so future readers do not
  "fix" it back.
- [Operator mid-change on a work branch when the skill runs] → clean-tree
  gate; the skill stops and asks, never auto-switches (sibling convention).
- [Trigger set drifts as new idioms appear] → semantic matching covers close
  forms; the Boundary section, not the phrase list, carries the safety work.