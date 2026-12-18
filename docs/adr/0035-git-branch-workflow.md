# 0035. Change-per-branch with PR integration

Several people work on this repository, yet every commit landed directly on
the unprotected `master`: nothing isolated "the code an agent analyzed" from
"the code the repository has now". Exploration surfaced two concrete failure
modes — local checkouts drift stale behind `origin/master` between sessions,
and an operator can start a session on a forgotten non-master branch and
silently analyze the wrong snapshot. The workflow now pins one code snapshot
per change on a branch, gates integration through the existing CI, and
concentrates conflict resolution at a single point: the PR.

What this commits to:

- **The branch is cut at change creation, not at explore start**
  (`cut-work-branch`, on `change.create.before`). Explore does not
  necessarily become a change, so anchoring at explore start would create
  dead branches — and there is no slug yet; at apply start, the proposal,
  design, and tasks would land on master. At creation the slug exists, so
  the branch is 1:1 with `openspec/changes/<slug>`.
- **Branch naming is `<login>/<slug>`**: `<login>` is
  `gh api user --jq .login`, lowercased; `<slug>` is the change name. The
  gh login is the identity that opens the PR, so branch owner and PR author
  coincide, and the prefix separates collaborators who share a slug
  (Dependabot's `dependabot/...` sets the precedent). A bare `<slug>` was
  rejected: cross-collaborator collisions. Falling back to
  `git config user.name` is forbidden — it is not the GitHub identity, and
  its current value (Cyrillic, with a space) is unusable as a prefix.
  Missing gh auth stops the action and asks the operator to authenticate.
- **The snapshot principle: pull once, pin, resolve at PR.** The pull
  happens only at explore start (`git pull --ff-only` on master); the
  branch pins HEAD at creation; there is no continuous master→branch sync
  during work; conflicts are resolved exactly once, at PR time. Pulling at
  a later stage would write artifacts against a newer commit while the
  analysis stayed on the explored one — a silent divergence. Periodic
  master merges into the branch were rejected: churn, and the conflicts
  get re-resolved repeatedly.
- **Every phase boundary gates on its expected branch** (explore and
  creation expect `master`; apply and archive expect the change's branch,
  discovered via `git branch --list '*/<slug>'` — the glob suffix survives
  a collaborator resuming someone else's change). A mismatch stops,
  reports, and asks the operator; nothing auto-switches or auto-decides.
  Auto-switching when clean was rejected: it silently changes the
  operator's context.
- **Conflicts resolve by merge, not rebase**: `git merge origin/master`
  into the work branch at PR time. Rebase rewrites the history of an
  already-open PR branch and forces a push; merge is safe for a shared
  branch and keeps the resolution visible as one merge commit.
- **The finale is a PR, never an agent merge**: `push-and-pr` (on
  `change.archive.completed`) commits only what the change produced, pushes
  the branch, and opens `gh pr create --base master` with the body from
  `proposal.md`. Merging stays human-only — review, conflict resolution,
  and CI interpretation are human judgment calls. Auto-merge on green CI
  was rejected: it removes that judgment from integration.
- **`master` protection includes admins**, with a PR and the CI `Check`
  required; no approval requirement (a solo author cannot approve their own
  PR — it would deadlock) and no up-to-date requirement (it would change
  the conflict model above). Without admin inclusion the owner — and agents
  acting as the owner — could bypass the protection, defeating the purpose;
  the admin escape hatch (temporarily disabling protection) is documented
  for emergencies only. Merged head branches delete automatically.
- **Explore rules live in `context`, the rest in lifecycle actions.**
  Explore has no hook, so its gate is a prose constraint every workflow
  reads (residual risk accepted — the stronger lifecycle gates cover every
  mutation point anyway); creation, apply, and archive gates are surfaced
  by the CLI at the exact hook points.

The workflow was bootstrapped by dogfooding: the change that introduced it
cut its own branch manually (the creation hook did not exist for it yet) and
landed through the new flow — the first live instance, with no transitional
special cases in the lifecycle instructions. The human-facing pipeline is
`docs/git-workflow.md`.

Superseded claims:

- Direct commits and pushes to `master` — replaced by branch-per-change
  with PR integration (the old `commit-and-push` archive action pushed the
  current branch, which was always `master`).