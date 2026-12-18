---
name: GitHub Merge
description: 'Merge exactly one pull request into master on an explicit operator request — validate, read-only review, diff-report gate, CI gating, conflict handling, merge commit, post-merge verification. Use when the operator asks to merge or land a specific PR — "merge PR #N", "land #N", "ship #N", "get #N merged", "push through #N", "integrate PR #N", "auto-merge #N", "merge when green", "смержи PR #N", "смерж PR #N", "смержи пиар #N", "смерж пиар #N", "вмержи #N", "принми PR #N", "слей #N", "замержь #N", "сделай мерж #N", "смержи когда позеленеет". Mode modifiers («без вопросов», «just merge», «without questions», «no questions», «merge blindly») skip only the diff-report gate; every hard stop remains. One PR per run. Boundary: approve, LGTM, review-only, and close are not merge requests — CI/review triage belongs to github-feedback; a bare "merge it" without a PR number is ambiguous and not a trigger; merging without a PR is out of scope — the workflow requires a PR.'
---

# GitHub Merge

One natural-language trigger ("merge PR #5", "смержи пиар #5") starts a
gated merge workflow for exactly one PR into `master`. The operator stays
in control at every point where the workflow makes a decision or causes an
irreversible effect. The skill is advertised by its frontmatter
`description` and loads on a matching prompt; it can also be force-loaded
by mentioning `@github-merge`.

Merging is never autonomous: this skill runs only on an explicit operator
request (ADR 0036). The human still owns every merge — the skill is the
mechanic, not the judge.

This skill owns only the merge mechanics — validation, review, the
diff-report gate, CI gating, conflict handling, the merge itself, and
verification. It delegates CI/review triage to `github-feedback` by id and
never restates it; there is no openspec delegation (merging is not
planning).

One PR per run: batch prompts («смержи все открытые PR») are out of scope;
if the prompt names several PRs, ask the operator which one to merge.

## Boundary

Anti-triggers — these do not load this skill:

- **Approve / LGTM** — approvals are disabled in this repo
  (`required_approving_review_count: 0`); "approve" and "LGTM" have no
  mechanics here and are not merge requests.
- **Review-only** — "review PR #N", "look at #N", CI/review triage belong
  to `github-feedback`.
- **Close** — closing a PR is a different action; this skill never closes.
- **A bare "merge it" without a PR number** — ambiguous, not a trigger.
  In-session gate answers («да, мержи», «merge it») are handled by the
  already-loaded skill and never need to re-trigger it.
- **Merging without a PR** — out of scope; the workflow requires a PR, and
  branch protection forbids direct merges anyway.

## 1. Fetch and validate (read-only)

Resolve the repository from the remote — never assume it:

```sh
git remote get-url origin    # e.g. git@github.com:Sheridan/mcp-gentoo.git
```

If there is no `origin`, or the remote is ambiguous, ask the operator which
repository to work against. Then verify `gh` authentication:

```sh
gh auth status
```

If it fails or lacks `repo` scope, report the output and stop — never
proceed blind. The validation phase is strictly read-only; a wrong load is
harmless because the operator can abort at any gate.

Validate the target:

```sh
gh pr view <N> --json state,isDraft,mergedAt,baseRefName
```

If `<N>` resolves to an issue rather than a PR (`gh pr view` cannot resolve
it while `gh issue view <N>` can), report "not a PR" and stop. The merge
proceeds only when all of these hold: the PR exists, `state` is OPEN,
`baseRefName` is `master`, it is not a draft, and it is not already merged.

The conflict phase needs checkouts, so the working tree must be clean:

```sh
git status --porcelain
```

A dirty tree → stop and ask (never auto-switch — sibling gate convention).

## 2. Review (read-only)

```sh
gh pr view <N> --json title,author,headRefName,mergeable,mergeStateStatus,reviews
gh pr diff <N>          # files, diffstat, substance
gh pr checks <N>        # CI state
```

No side effects in this phase.

## 3. Diff-report gate

Summarize what the PR changes — files, diffstat, substance — plus the CI
state and review comments, then offer **merge / stop** and wait for the
operator's answer. This is the only gate the "no questions" mode skips
(section 4).

## 4. No-questions mode

Triggered by modifiers on the same request: «без вопросов», «just merge»,
«without questions», «no questions», «merge blindly». The mode means "don't
narrate at me", not "bypass safety": it skips only the diff-report gate
(section 3). Hard stops remain in every mode:

- red CI (section 5);
- complex conflicts (section 6);
- draft PR, non-PR target, foreign base, dirty tree (section 1).

Full autonomy — resolving complex conflicts too, merging through — is
rejected: silent semantic merges are exactly the failure the workflow
exists to prevent.

## 5. CI state: red is physics, pending is a mode split

- **Red** → hard stop in every mode. Branch protection (`Check` required,
  `enforce_admins: true`) makes the merge physically impossible regardless
  of mode; report and offer `github-feedback` triage. This is a report, not
  a question.
- **Pending, normal mode** → ask: wait (suggested default — CI runs in
  minutes, `gh pr checks --watch`) / `gh pr merge <N> --auto` / abort.
- **Pending, "no questions" mode** → `gh pr merge <N> --auto` — GitHub
  merges when green; report "queued" with the PR URL and exit. This is the
  honest expression of "don't ask me": the decision is delegated to
  GitHub's own queue, not skipped.
- After a conflict resolution + push, CI re-runs on the new head; the same
  pending/red logic applies to the new head, never to the stale run.

## 6. Conflicts: rule-determined triviality, specs/prose escalate

`mergeable` CLEAN → straight to section 7 (merge). Otherwise, the mechanics:

```sh
gh pr checkout <N>
git fetch origin               # refresh origin/master — never merge a stale ref
git merge origin/master        # into the PR branch — never rebase (ADR 0035)
make check                     # safety net before push
git push                       # never force
```

The resolution commit stays visible in the PR and — via the merge-commit
method — in master.

A conflict is **trivial** only when both hold:

1. a rule determines the resolution — keep-both for disjoint additions
   (separate hunks, separate list entries, README tools rows), or
   newer-version-wins + `uv lock` regeneration for version conflicts;
2. the result is verified by `make check` (plus regeneration where
   applicable).

Everything else is **complex**: the same function/block edited on both
sides; deletion vs modification; prose (docs, ADRs, `openspec/specs/`); any
keep-both that could be semantically wrong. Specs and prose conflicts
escalate by default — requirement text is semantic, and two changes
touching the same capability can contradict while remaining syntactically
mergeable. Complex → show both sides plus the agent's reading of each
side's intent, ask the operator.

**Dependabot version conflicts**: newer-version-wins + `uv lock`; the gate
additionally reports staleness ("master already has ≥ this version — the
merge is near-empty; proceed?").

**Safety net**: after any trivial resolution, `make check` must pass; red →
the resolution was wrong → reclassify as complex and escalate with the
failed attempt as evidence.

## 7. Merge

```sh
gh pr merge <N> --merge        # merge commit, GitHub's default subject
```

The merge-commit method ("Merge pull request #N from …" — contains the PR
number; no custom subject) is the operator's choice (ADR 0036); it keeps
branch topology and conflict resolutions visible in master's history. Use
`--auto` instead when queued on pending CI (section 5).

On failure (protection, race, 405) stop and report — never force, never
retry-loop. A 405 → re-check `mergeable` and report.

## 8. Verify

```sh
git switch master
git pull --ff-only
gh pr view <N> --json state,mergedAt,mergeCommit
```

Confirm the merge landed — `state` is MERGED and `mergeCommit.oid` names the
merge commit now on `master`; report the PR URL and that SHA. The head
branch is deleted automatically (`delete_branch_on_merge: true`). After any
conflict resolution, the report names every resolution — reverting is one
`git revert` away.