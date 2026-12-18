# Proposal

## Why

The git workflow ends where automation stops: "Integration — a human reviews
the PR, resolves conflicts if any, and merges on green CI"
(docs/git-workflow.md), and both `docs/git-workflow.md` and
`openspec/config.yaml` state absolutely that "the agent never merges". The
operator wants the mechanics of integration — diff review, conflict handling,
CI gating, the merge itself — executable by the agent on an explicit request
("merge PR #5", "смерж пиар #5"), with human judgment kept in the loop at
every decision point. This change adds that gated path and reframes the
absolute prohibition as "never merge autonomously — only on an explicit
operator request through the `github-merge` skill".

## What Changes

- **New project-level skill `github-merge`**
  (`.opencode/skills/github-merge/SKILL.md`): merges exactly one PR into
  `master` under operator gates — read-only review (diff, checks,
  mergeability, reviews) → diff-report gate (skipped only in "no questions"
  mode) → CI state check → conflict handling → `gh pr merge --merge` →
  post-merge verification on `master`.
- **Merge method**: merge commit (`gh pr merge --merge`, GitHub's default
  subject "Merge pull request #N from …"), chosen by the operator; it changes
  master's history shape relative to PRs #15/#16, which landed as
  single-parent commits.
- **Triggers**: full RU+EN phrase set — merge / land / ship / get merged /
  push through / integrate / auto-merge / merge when green; смержи/смерж PR,
  смержи/смерж пиар, вмержи, принми, слей, замержь, «сделай мерж», «смержи
  когда позеленеет» — with mode modifiers («без вопросов» / «just merge» /
  «without questions» / «merge blindly») and explicit anti-trigger boundaries
  (approve, review-only, LGTM, close, bare "merge it", no-PR merges).
- **"No questions" mode**: skips only the diff-report gate; hard stops remain
  always — red CI, complex conflicts, draft PR, non-PR target, foreign base,
  dirty tree.
- **Conflict policy**: resolve by `git merge origin/master` into the PR
  branch (never rebase, per ADR 0035). A conflict is trivial only when a rule
  determines the resolution (keep-both, newer-version-wins + `uv lock`
  regeneration) and `make check` verifies it; specs/prose/semantic conflicts
  escalate to the operator with both sides. Dependabot version conflicts
  additionally report PR staleness at the gate.
- **CI policy**: red CI is a hard stop in every mode (branch protection makes
  the merge physically impossible); pending CI splits by mode — normal mode
  asks (wait / `--auto` / abort), "no questions" mode uses `gh pr merge
  --auto`.
- **Docs and config alignment**: new ADR 0036 (agent-assisted merging under
  operator gates), qualifying edits to `docs/git-workflow.md` ("the agent
  never merges") and `openspec/config.yaml` context ("merging is human-only");
  boundary edit in `.opencode/skills/github-feedback/SKILL.md` (merge requests
  belong to `github-merge`). The `push-and-pr` lifecycle action's "never
  merge at archive time" rule stays — it is a separate truth.

This change is **pure tooling**: it adds a project-level OpenCode skill and
aligns documentation. It introduces no spec-level behavior — no MCP tool,
server behavior, or host-facing requirement changes — so the change carries
`skip_specs: true`. It touches none of the named conventions (logging,
Portage access, packaging, deployment, secrets).

## Capabilities

### New Capabilities

None — pure tooling (see above); `skip_specs: true` is set in
`.openspec.yaml`. The project's specs describe MCP server behavior; the
existing project skills (github-issue, github-feedback) have never had spec
coverage, and this change follows that precedent.

### Modified Capabilities

None.

## Impact

- **New file**: `.opencode/skills/github-merge/SKILL.md`.
- **Modified files**: `.opencode/skills/github-feedback/SKILL.md` (boundary),
  `docs/git-workflow.md` (integration section), `openspec/config.yaml`
  (context qualification), `docs/adr/` (new ADR 0036).
- **No code, no dependencies, no MCP tools**: `make check` is unaffected by
  the change's content; verification is documentation review plus a live
  trial of the skill on a real PR.
- **Environment constraints verified during exploration** (not assumed):
  - `master` protection: required status check `Check`, `enforce_admins:
    true`, `required_approving_review_count: 0`, `delete_branch_on_merge:
    true` (verified via `gh api`);
  - the repository allows all three merge methods; the operator chose merge
    commit;
  - PRs #15 and #16 landed on `master` as single-parent commits with a `(#N)`
    subject suffix — the merge-commit method intentionally changes this
    history shape;
  - `gh` is authenticated as `Sheridan`; `origin` is `Sheridan/mcp-gentoo`;
    default branch is `master`;
  - CI is the `Check` run from `.github/workflows/ci.yml`.