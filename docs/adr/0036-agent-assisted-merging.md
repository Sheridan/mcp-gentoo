# 0036. Agent-assisted merging under operator gates

ADR 0035 ends the pipeline at integration — "The agent never merges"
(docs/git-workflow.md); review, conflict resolution, and CI interpretation
are human judgment calls. The operator now wants the mechanics of that step executable by the
agent on an explicit request ("merge PR #5", "смержи пиар #5"), with human
judgment kept in the loop at every decision point. The reframe is precise:
merging is **never autonomous** — it happens only on an explicit operator
request through the `github-merge` skill, under its gates. The human still
owns every merge; the skill is the mechanic, not the judge.

What this commits to:

- **The merge runs only on an explicit request.** The `github-merge` skill
  (`.opencode/skills/github-merge/SKILL.md`) loads on a merge trigger —
  canonical EN and RU forms ("merge PR #N", "смержи пиар #N") — and nowhere
  else. Unprompted or scheduled auto-merge is out of scope; `--auto` appears
  only as the pending-CI behavior inside a run. One PR per run.
- **The merge method is the merge commit** (`gh pr merge --merge`, GitHub's
  default subject "Merge pull request #N from …"), the operator's choice.
  It keeps branch topology in master's history and keeps conflict
  resolutions visible as a merge commit on master — aligned with ADR 0035's
  merge-not-rebase philosophy. Alternatives: squash matches the observed
  history of PRs #15/#16 (single-parent commits, `(#N)` subject suffix) but
  collapses the branch and hides conflict resolutions; rebase-merge is
  rejected by ADR 0035 (it rewrites an open PR's history and forces a
  push). Accepted consequence: master's history shape changes relative to
  #15/#16 — recorded here so future readers do not "fix" it back.
- **The gates.** Validate (repo from `origin`, never assumed; `gh` auth;
  PR open, based on `master`, not draft, not merged; clean working tree) →
  read-only review → diff-report gate → CI state → conflicts → merge →
  post-merge verification on `master`. The diff-report gate is the only
  gate the "no questions" mode («без вопросов» / «just merge») skips; hard
  stops remain in every mode: red CI, complex conflicts, draft PR, non-PR
  target, foreign base, dirty tree. The mode means "don't narrate at me",
  not "bypass safety".
- **CI policy.** Red CI is a hard stop in every mode — branch protection
  (the `Check` requirement, `enforce_admins: true`) makes the merge
  physically impossible; it is a report, not a question. Pending CI splits
  by mode: normal asks (wait / `--auto` / abort), "no questions" queues
  with `gh pr merge --auto` — the decision is delegated to GitHub's own
  queue, not skipped.
- **Conflicts stay rule-determined.** Trivial only when a rule determines
  the resolution (keep-both for disjoint additions; newer-version-wins +
  `uv lock` regeneration for version conflicts) and `make check` verifies
  it. Everything else — semantic, prose, and specs conflicts — escalates to
  the operator with both sides: requirement text is semantic, and a
  30-second operator look beats a silent wrong merge. Resolution is
  `git merge origin/master` into the PR branch, never rebase (ADR 0035),
  pushed without force.
- **The separate truths stay.** `push-and-pr`'s "never merge at archive
  time" is untouched — it is a different rule (do not merge right after
  opening a PR), not a contradiction. Branch protection, the CI `Check`
  requirement, and every ADR 0035 gate remain in force.

Superseded claims:

- "The agent never merges" (docs/git-workflow.md) and "merging is
  human-only" (`openspec/config.yaml` context) — qualified to "merging is
  never autonomous; only on an explicit operator request through
  `github-merge`, under its gates". The prohibition was absolute; the
  judgment it protected — the human owns every merge — is unchanged. The
  `github-feedback` boundary now delegates merge requests to `github-merge`.