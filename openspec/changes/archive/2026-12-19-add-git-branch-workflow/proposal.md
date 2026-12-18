# Proposal

## Why

Several people work on this repository, yet every commit lands directly on the
unprotected `master`: nothing isolates "the code an agent analyzed" from "the
code the repository has now". Exploration surfaced two concrete failure modes:
local checkouts drift stale behind `origin/master` between sessions, and an
operator can start a session on a forgotten non-master branch and silently
analyze the wrong snapshot. A branch-per-change workflow with pull requests
into `master` pins one code snapshot per change, gates integration through the
existing CI, and concentrates conflict resolution at a single point: the PR.

## What Changes

- `openspec/config.yaml`:
  - New `context` rule for explore sessions: verify the current branch is
    `master` before anything else (mismatch or detached HEAD -> stop and ask
    the operator), then `git pull --ff-only` (dirty tree, missing upstream, or
    failure -> report and ask; never stash, merge, rebase, or force).
  - New lifecycle action on `change.create.before` (auto): master gate;
    `git fetch` and compare HEAD with `origin/master` (equal -> proceed;
    behind -> ask the operator whether to fast-forward or branch from the
    current snapshot); derive the branch owner from `gh api user --jq .login`
    (lowercased; missing gh auth -> stop and ask, never fall back to
    `git config user.name`); `git switch -c <login>/<slug>`.
  - New lifecycle action on `change.apply.before` (auto): verify the current
    branch is the change's branch (`git branch --list '*/<slug>'`; zero or
    multiple matches -> ask the operator).
  - Rework `commit-and-push` (trigger `change.archive.completed`, auto) into
    `push-and-pr`: same branch gate; commit on the branch, push the branch,
    `gh pr create --base master` with the body generated from `proposal.md`.
    Merging stays human-only; the agent never merges.
- New `docs/git-workflow.md` (human-facing pipeline: gates, naming, snapshot
  principle, conflict policy), a pointer line in `AGENTS.md`, and ADR
  `docs/adr/0035-git-branch-workflow.md`.
- One-time GitHub settings that enforce the workflow: branch protection on
  `master` (direct pushes restricted for everyone including admins, pull
  request required, CI check `Check` must pass; no approval requirement, so a
  solo PR is not blocked) and automatic deletion of merged head branches.
  **BREAKING** (workflow level, not code): direct pushes to `master` stop
  working, and `commit-and-push` is replaced by `push-and-pr`.
- Bootstrap: this change cuts its own branch manually at apply start
  (`sheridan/add-git-branch-workflow`) and lands through the new PR flow -
  the first live instance of the workflow, with no transitional special cases
  baked into lifecycle actions.

## Capabilities

None. This change is pure tooling: workflow configuration
(`openspec/config.yaml`), documentation, and GitHub repository settings. No
spec-level server behavior changes, so `skip_specs: true` is set in
`.openspec.yaml`. Verified against the spec inventory: all existing capabilities
cover server behavior (authorization, packages, portage, ...); none covers
repository workflow, and none should.

## Impact

- Every future change: artifacts and code live on a `<login>/<slug>` branch;
  archiving opens a PR instead of pushing to `master`.
- Every explore session: gated by the master check plus the start-up pull.
- GitHub repository settings change once (protection, auto-delete); the
  Dependabot flow is unaffected (its branches are not `master`).
- No server code, tools, tests, or CI configuration changes; `make check`
  stays green because no code is touched.
- Environment constraints verified during exploration (not assumed): `gh` is
  installed and authenticated as `Sheridan` with `repo` scope; `master` is
  currently unprotected (`gh api repos/.../branches/master/protection` -> 404);
  `ci.yml` already triggers on `push` (any branch) and `pull_request`;
  Dependabot already uses the `<prefix>/...` convention
  (`dependabot/uv/ruff-0.17.7`, PR #15 merged); `git config user.name` is
  "Горлов Максим" (Cyrillic, space) - unusable as a branch prefix, which is
  why the branch owner comes from the GitHub login.
- Affected conventions: the change process (OpenSpec lifecycle) and docs (new
  workflow doc + ADR + AGENTS.md pointer). Untouched: logging, Portage access,
  packaging, deployment, secrets.