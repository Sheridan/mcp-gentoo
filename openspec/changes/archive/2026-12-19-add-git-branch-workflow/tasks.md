# Tasks

## 1. Bootstrap (apply start)

- [x] 1.1 Determine whether the `change.apply.before` hook fires per apply session or once per change (run `openspec instructions apply --change "add-git-branch-workflow" --json` and inspect its lifecycle handling; record the answer). If per-session firing is not confirmed, the apply branch gate must also be duplicated into the context rule in task 2.1. Verification: the answer is recorded in the session, and task 2.1's rule text reflects it.
- [x] 1.2 Cut the bootstrap branch manually (the `change.create.before` hook does not exist for this change yet): verify the current branch is `master`, then `git switch -c sheridan/add-git-branch-workflow` from master HEAD. Verification: `git branch --show-current` prints `sheridan/add-git-branch-workflow` and `git branch --list '*/add-git-branch-workflow'` returns exactly one match.

## 2. openspec/config.yaml: context rule and lifecycle actions

- [x] 2.1 Add the explore-start rule to `context`: verify the current branch is `master` before anything else (mismatch or detached HEAD -> stop and ask the operator: switch / continue without pull / abort), then `git pull --ff-only` (dirty tree, missing upstream, or failure -> report and ask; never stash, merge, rebase, or force); note the snapshot principle (pull once, branch pins HEAD) and point to `docs/git-workflow.md`. If task 1.1 left the apply-hook semantics unconfirmed, duplicate the apply branch gate (`git branch --list '*/<slug>'`, mismatch -> ask) into this rule. Verification: the rule is visible in the config and `openspec lifecycle actions` exits 0, proving the file still parses.
- [x] 2.2 Add lifecycle action `cut-work-branch` (mode auto) with trigger `on: change.create.before`: master gate; `git fetch` and compare HEAD with `origin/master` (equal -> proceed; behind -> ask the operator: fast-forward and branch from the updated master, or branch from the current HEAD snapshot); derive `<login>` from `gh api user --jq .login` lowercased (missing gh auth -> stop and ask the operator to authenticate; never fall back to `git config user.name`); `git switch -c <login>/<slug>`. Verification: `openspec lifecycle actions --at change.create.before --json` lists `cut-work-branch` with mode auto, and its instructions cover gate, fetch-compare, gh-login derivation with stop-on-no-auth, and the `<login>/<slug>` switch (cross-check design.md decisions 2, 4, 5).
- [x] 2.3 Add lifecycle action for the apply branch gate (mode auto) with trigger `on: change.apply.before`: discover the expected branch via `git branch --list '*/<slug>'` (exactly one match -> proceed; zero or several -> ask the operator); on mismatch or ambiguity stop, report (branch, dirty/clean, unpushed commits), and ask. Verification: `openspec lifecycle actions --at change.apply.before --json` lists the action with mode auto.
- [x] 2.4 Rework `commit-and-push` into `push-and-pr` (rename the action id, keep trigger `change.archive.completed`, mode auto): same branch gate as 2.3; commit the work on the branch staging only what the change produced (keep the old action's "do not sweep in unrelated untracked files" rule); push the branch; `gh pr create --base master` with the body generated from `proposal.md`; never merge (merging stays human-only). Verification: `openspec lifecycle actions --at change.archive.completed --json` shows `push-and-pr` (auto), `grep -r commit-and-push openspec/config.yaml` returns nothing, and the instructions include the PR body source and the human-only merge rule (cross-check design.md decision 7).

## 3. Documentation

- [x] 3.1 Write `docs/git-workflow.md`: the pipeline (explore pull -> branch at change creation -> work -> PR), phase gates and their expected branches, `<login>/<slug>` naming, the snapshot principle, conflict resolution by merge (not rebase), gh authentication as a prerequisite, and the protection escape hatch (admin can temporarily disable protection). Verification: `make doc` succeeds with the new page in the built site, and a review against design.md confirms every decision (1-10) is reflected.
- [x] 3.2 Write ADR `docs/adr/0035-git-branch-workflow.md`: change-per-branch with PR integration, the snapshot principle, and the key alternatives (explore-start anchoring, bare slug, rebase, admin bypass). Verification: the file exists with number 0035, follows the format of existing ADRs (compare 0034), and `make doc` builds.
- [x] 3.3 Add a pointer line to `AGENTS.md`: workflow rules live in `docs/git-workflow.md`, lifecycle actions in `openspec/config.yaml`. Verification: the diff to AGENTS.md is pointer-style only (matching the file's "pointers, not rules" header) and adds no rule text.

## 4. GitHub enforcement (one-time)

- [x] 4.1 Enable branch protection on `master`: restrict direct pushes for everyone including admins, require a pull request, require the CI status check (`Check` from ci.yml); no approval requirement, no up-to-date requirement (design.md decision 9). Verification: `gh api repos/Sheridan/mcp-gentoo/branches/master/protection` returns the protection JSON (previously 404) with the push restriction and the required `Check` status.
- [x] 4.2 Enable automatic deletion of merged head branches. Verification: `gh api repos/Sheridan/mcp-gentoo --jq .delete_branch_on_merge` prints `true`.

## 5. Integration check

- [x] 5.1 Run the full check on the branch. Verification: `make check` exits 0 (no code is touched, so it must stay green) and `openspec validate add-git-branch-workflow` reports no errors.

## Workflow follow-up

- On archive, the reworked `push-and-pr` action fires: it commits, pushes `sheridan/add-git-branch-workflow`, and opens the PR against `master` - this is the first live instance of the workflow (design.md decision 8).
- Human: review the PR, resolve conflicts if any by merging `origin/master` into the branch, and merge on green CI.
- After the merge: confirm the branch was auto-deleted and that protection is active; the new pipeline then applies to all subsequent changes automatically.