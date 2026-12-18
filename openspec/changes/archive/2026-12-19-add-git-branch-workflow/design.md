# Design

## Context

See proposal.md - Why. Current state that shapes the approach (all verified
during exploration, not assumed):

- All work lands directly on `master`; `master` has no branch protection
  (`gh api repos/.../branches/master/protection` -> 404).
- OpenSpec lifecycle hooks cover only `change.create.*`, `change.apply.*`,
  `change.archive.*`; **explore has no hook**, so explore-phase rules can only
  live in `openspec/config.yaml` `context` (read by every workflow).
- The project already runs one lifecycle action: `commit-and-push` (auto, on
  `change.archive.completed`) commits and pushes the current branch (today:
  `master`) to origin.
- CI (`.github/workflows/ci.yml`) already triggers on `push` (any branch) and
  `pull_request` - PRs are validated with zero workflow changes.
- `gh` is installed and authenticated as `Sheridan` with `repo` scope - enough
  for `gh pr create` and branch-protection settings.
- Dependabot already uses the `<prefix>/...` branch convention
  (`dependabot/uv/ruff-0.17.7`; PR #15 merged) - precedent for the naming
  culture.
- `git config user.name` is "Горлов Максим" (Cyrillic + space) - unusable as a
  branch prefix.

Enforcement asymmetry to keep in mind: `context` is a prose constraint the
agent follows; lifecycle actions are surfaced by the CLI at exact hook points
(stronger).

## Goals / Non-Goals

**Goals:**

- Encode the branch pipeline (gates, naming, snapshot principle, PR finale)
  in `openspec/config.yaml`, docs, and one-time GitHub settings.
- One code snapshot per change, pinned by a branch; conflicts resolved exactly
  once, at PR time.
- Operator-in-the-loop at every ambiguity: gates stop and ask; never auto
  stash, auto merge, or auto-decide.
- Bootstrap the workflow with the change that introduces it - no transitional
  special cases in lifecycle instructions.

**Non-Goals:**

- No server code, tools, tests, or CI workflow changes.
- No parallel-change tooling (git worktrees, multi-branch sessions) - revisit
  later.
- No rewriting or cleaning master history; no Dependabot config changes.
- Repo-local only; no store-level (multi-repo) considerations.

## Decisions

### 1. Branch anchor: change creation, not explore start

The `change.create.before` lifecycle action (mode auto) cuts the work branch.

- Rationale: explore does not necessarily become a change, so anchoring at
  explore start would create dead branches; at change creation the slug
  exists, so the branch name is 1:1 with `openspec/changes/<slug>`; the
  lifecycle mechanism is already in use in this project.
- Alternatives: explore start (dead branches, no name yet); apply start
  (proposal/design/tasks would land on master).

### 2. Branch naming: `<login>/<slug>`

`<login>` = `gh api user --jq .login`, lowercased; `<slug>` = change name.

- Rationale: the gh login is the identity that opens the PR, so branch owner
  and PR author coincide; gh auth is already a pipeline prerequisite (decision
  7), so deriving the owner from gh fails early instead of silently picking a
  wrong name; the prefix separates collaborators who happen to share a slug;
  Dependabot sets the `<prefix>/...` precedent.
- Fallback to `git config user.name` is forbidden: the current value is
  Cyrillic + space (invalid as a branch prefix) and is not the GitHub identity.
- Alternatives: bare `<slug>` (cross-collaborator collisions); explore topic
  name (no 1:1 with the change); email local-part (differs from the GitHub
  login -> branch owner would not match the PR author).

### 3. Snapshot principle: pull once, pin, resolve at PR

Pull happens only at explore start (`git pull --ff-only` on master); the
branch pins HEAD at creation; there is no continuous master->branch sync
during work; conflicts are resolved exactly once, at PR time.

- Rationale: explore analyzes commit X; pulling at a later stage would write
  artifacts against Y while the analysis stayed on X - a silent divergence
  ("explore studied one thing, the code is another"). The branch is the
  natural carrier of the snapshot: master may move, the branch does not care.
- Alternatives: always fetch+ff at creation (reintroduces the divergence from
  explore's analysis); periodic master merges into the branch (churn, violates
  snapshot purity, re-resolves conflicts repeatedly).

### 4. Phase gates: expected branch at every boundary

Every phase boundary has an expected branch. Check
`git branch --show-current` before any mutation; detached HEAD (empty output)
counts as a mismatch. On mismatch: stop, report (current branch, dirty/clean,
unpushed commits), and ask the operator (switch to the expected branch /
continue here / abort). Never auto-decide.

- Explore start: expected `master`. The gate runs before the pull - on a wrong
  branch `pull --ff-only` would fetch that branch's upstream and explore would
  silently analyze the wrong snapshot.
- Change creation: expected `master`.
- Apply / archive: expected the change's branch, discovered via
  `git branch --list '*/<slug>'` (exactly one match -> that branch; zero or
  several -> ask). The glob suffix survives a collaborator resuming someone
  else's change, where the author's login differs from the current gh login.
- Rationale: operator forgetfulness ("started explore on a stale branch") is
  the failure mode; the gate turns it into an explicit choice. Gates do not
  forbid non-master branches - exploring in-progress change code on its branch
  stays legal with operator consent (then no pull; the snapshot is that
  branch's HEAD).
- Alternatives: auto-switch when clean (silently changes the operator's
  context); gate at explore only (leaves the creation hook undefined on a
  non-master branch).

### 5. Fetch-compare at creation

The creation hook runs `git fetch`, then compares HEAD with `origin/master`:
equal -> cut the branch silently; behind -> stop and ask the operator:
fast-forward and branch from the updated master, or branch from the current
HEAD (the explore snapshot).

- Rationale: the hook cannot mechanically know whether a pull happened in this
  session (explore yesterday vs direct propose today), so the operator owns the
  snapshot decision - the same philosophy as the gates. `fetch` does not touch
  the working tree, so the comparison is safe.
- Alternatives: always ff (divergence from explore's analysis, decision 3);
  never fetch (branch from a stale base when no explore preceded).

### 6. Conflict resolution: merge, not rebase

At PR time, resolve conflicts by `git merge origin/master` into the work
branch; the agent assists on request; non-trivial conflicts escalate to the
operator.

- Rationale: rebase rewrites the history of an already-open PR branch and
  forces a push; merge is safe for a shared branch and keeps the resolution
  visible as a single merge commit.
- Alternatives: rebase (history rewrite + force-push on an open branch);
  GitHub web editor (insufficient for multi-file or complex conflicts).

### 7. PR finale: rework `commit-and-push` into `push-and-pr`

Auto action on `change.archive.completed` (rename the action id and update the
trigger): same branch gate as decision 4; then commit the work on the branch
(stage only what the change produced - keep the old action's "do not sweep in
unrelated untracked files" rule), push the branch, and `gh pr create --base
master` with the body generated from `proposal.md`. Merging stays human-only;
the agent never merges.

- Rationale: the operator chose auto PR at archive; gh is authenticated with
  `repo` scope; merging is a human judgment call (review, conflicts, CI
  interpretation).
- Alternatives: push the branch only and open the PR manually (operator
  rejected - extra ceremony at the worst moment); auto-merge on green CI
  (removes human judgment from integration).

### 8. Bootstrap: dogfooding, no special cases

This change cuts its own branch manually at apply start
(`sheridan/add-git-branch-workflow` from master HEAD - the
`change.create.before` hook does not exist for this change yet), does all work
there, and lands through the new `push-and-pr` flow: the first live instance
of the workflow.

- Rationale: lifecycle instructions stay clean for all future changes (no
  transitional special cases); the whole flow (gates, `gh pr create`, CI on
  the PR, merge) gets validated on a real change; gh and CI readiness are
  verified, so the risk is low.
- Alternatives: land via the old path (the last direct push to master) -
  rejected: at archive time the reworked action is already in effect, its gate
  would find no branch for this change, forcing a special case or a manual
  override; the validation opportunity would also be lost.

### 9. Enforcement: master protection + auto-delete (one-time GitHub settings)

Branch protection on `master`: restrict direct pushes for everyone including
admins; require a pull request; require the CI check (`Check` from ci.yml). No
approval requirement (a solo author cannot approve their own PR - it would
block the workflow). No "require branches to be up to date" (keeps the
conflict model of decision 6). Enable automatic deletion of merged head
branches.

- Rationale: without admin inclusion, the owner - and agents acting as the
  owner - could bypass protection, defeating the purpose; the approval
  requirement would deadlock solo merges; the CI requirement reuses the
  existing per-PR trigger with zero workflow changes.
- Ordering is safe: protection blocks direct pushes (nothing pushes directly
  anymore after decision 8) and gates merges on CI, so it can be enabled
  before the bootstrap PR merges.
- Alternatives: no protection (unenforced convention); admin bypass (agents
  could bypass it); approvals + up-to-date required (blocks solo workflow,
  changes the conflict model).

### 10. Placement: context for explore, lifecycle for the rest

The explore-phase rule (gate + pull) lives in `openspec/config.yaml` context -
explore has no lifecycle hook. The creation, apply, and archive gates live in
lifecycle actions - surfaced by the CLI at exact hook points. The load-bearing
decision gets a short ADR (`docs/adr/0035-git-branch-workflow.md`); the
human-facing pipeline gets `docs/git-workflow.md` plus a pointer line in
`AGENTS.md` (pointers, not rules).

- Rationale: matches the OpenSpec mechanism inventory and the project
  conventions (ADRs for load-bearing decisions; AGENTS.md stays a pointer
  file).

## Risks / Trade-offs

- [The explore gate is a prose constraint - explore has no hook] -> the rule
  is the first step after the explore skill reads context, cheap and
  idempotent; the stronger lifecycle gates cover every mutation point anyway.
  Residual risk accepted.
- [`change.apply.before` firing semantics unverified (per apply session vs
  once per change)] -> the first apply task verifies it; fallback: duplicate
  the gate check into the context rule (every session reads context), so the
  gate holds under either semantics.
- [Protection blocks an emergency direct push] -> documented escape hatch: the
  repo admin temporarily disables protection in GitHub settings; noted in
  docs/git-workflow.md.
- [A collaborator without gh auth cannot cut branches or open PRs] -> the
  actions stop with an explicit "authenticate gh" message; gh is listed as a
  prerequisite in docs/git-workflow.md.
- [Several parallel changes mean several live branches; wrong-branch confusion]
  -> the gates verify the expected branch at every boundary; worktree tooling
  is explicitly out of scope.
- [The bootstrap PR is blocked while CI is red] -> fix forward on the branch;
  acceptable for the first instance.
- [Auto-delete removes the branch after merge] -> the PR page keeps the full
  history; minor.

## Migration Plan

1. Apply start: verify the `change.apply.before` semantics (risk above); cut
   `sheridan/add-git-branch-workflow` from master HEAD manually (bootstrap,
   decision 8).
2. On the branch: edit `openspec/config.yaml` (context rule +
   `cut-work-branch` + apply gate + reworked `push-and-pr`); write
   `docs/git-workflow.md`, ADR `docs/adr/0035-git-branch-workflow.md`, and the
   `AGENTS.md` pointer.
3. Enable the GitHub settings (protection, auto-delete) - safe before the PR
   per decision 9.
4. Archive -> `push-and-pr` fires -> PR opens -> a human reviews, resolves
   conflicts if any, and merges on green CI.
5. After the merge: confirm protection is active and no direct-push path
   remains; auto-delete removes the branch.

Rollback: before the merge - close the PR, delete the branch, master untouched.
After the merge - disable protection in the repo settings and revert the
config/docs commit (itself via PR under the new workflow).