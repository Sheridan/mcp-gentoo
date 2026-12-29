# Git workflow

Work lands on `master` only through pull requests. Every change lives on its
own `<login>/<slug>` branch, pinned to one code snapshot; integration is
gated by CI and finished by a human. This page is the human-facing pipeline;
the load-bearing decisions are in
[ADR 0035](adr/0035-git-branch-workflow.md), and the machine-readable rules
live in `openspec/config.yaml` (the explore-start rule in `context`, the
creation/apply/archive gates as `lifecycle` actions).

## Prerequisites

- **`gh` installed and authenticated** (`gh auth status` clean, `repo`
  scope). The branch owner is derived from the GitHub login and the PR is
  opened with `gh`; there is no fallback to `git config user.name` — that
  value is not the GitHub identity (here it is Cyrillic with a space,
  unusable as a branch prefix). A collaborator without gh auth stops at the
  first gate and is asked to authenticate (`gh auth login`).
- A working `git` checkout of `Sheridan/mcp-gentoo` with push access to
  origin.

## The pipeline

1. **Explore** — on `master`, gated, then `git pull --ff-only` (see below).
   Analysis happens against one snapshot.
2. **Change creation** — the `cut-work-branch` lifecycle action cuts
   `<login>/<slug>` from the current master snapshot; the proposal, design,
   and tasks are written on the branch.
3. **Apply** — the `verify-work-branch` lifecycle action confirms the working
   tree is on the change's branch; implementation happens there.
4. **Archive** — the `push-and-pr` lifecycle action commits the finished work
   on the branch, pushes it, and opens a pull request against `master` with
   the body generated from the change's `proposal.md`.
5. **Integration** — a human reviews the PR, resolves conflicts if any (by
   merge — see below), and merges on green CI; on an explicit request the
   agent executes the mechanics through the `github-merge` skill
   (`.opencode/skills/github-merge/SKILL.md`). The merged branch is deleted
   automatically.

Merging is never autonomous — only on explicit operator request through the
`github-merge` skill, under its gates (ADR 0036). Review, conflict
resolution, and CI interpretation remain human judgment calls; the skill is
the mechanic, not the judge.

## Releases

Releases are downstream of this pipeline: a version lands on `master`
through ordinary PRs (the release-prep and versioned-ebuild changes), and
the release mechanics — version-increment analysis, the `make release`
gate, the `v<version>` tag, the GitHub release — are orchestrated by the
release skill (`.opencode/skills/release/SKILL.md`; prompts like "делаем
релиз", "make a release" trigger it). `make release` itself is a read-only
gate-runner that verifies and never mutates; the load-bearing decisions
are in [ADR 0040](adr/0040-release-process.md). The skill never merges
autonomously — PR landing stays with `github-merge`.

## Phase gates

Every phase boundary checks the expected branch before any mutation
(`git branch --show-current`; a detached HEAD — empty output — counts as a
mismatch):

| Phase | Mechanism | Expected branch |
|---|---|---|
| Explore start | `context` rule in `openspec/config.yaml` (explore has no hook) | `master` |
| Change creation | `cut-work-branch` (`change.create.before`) | `master` |
| Apply | `verify-work-branch` (`change.apply.before`) | the change's branch |
| Archive | `push-and-pr` (`change.archive.completed`) | the change's branch |

The change's branch is discovered with `git branch --list '*/<slug>'`:
exactly one match is that branch; zero (never cut) or several (cut under more
than one login) mean stop and ask. The glob suffix survives a collaborator
resuming someone else's change, where the author's login differs from the
current gh login.

On a mismatch the gate stops, reports (current branch, dirty/clean, unpushed
commits), and asks the operator: switch to the expected branch, continue
here, or abort. Nothing auto-switches or auto-decides. Gates do not forbid
non-master branches: exploring in-progress change code on its branch stays
legal with operator consent — then there is no pull, and the snapshot is
that branch's HEAD.

## Naming: `<login>/<slug>`

`<login>` is `gh api user --jq .login`, lowercased; `<slug>` is the change
name. The gh login is the identity that opens the PR, so branch owner and PR
author coincide; the prefix separates collaborators who happen to share a
slug; Dependabot already sets the `<prefix>/...` precedent
(`dependabot/uv/...`). At creation, if the branch already exists, the action
stops and reports instead of forcing or reusing it.

## The snapshot principle

The pull happens **once**, at explore start; the branch **pins HEAD** at
creation; there is no continuous master→branch sync during work; conflicts
are resolved **exactly once**, at PR time. Explore analyzes commit X;
pulling at a later stage would write artifacts against Y while the analysis
stayed on X — a silent divergence. The branch is the natural carrier of the
snapshot: master may move, the branch does not care.

The creation gate cannot mechanically know whether a pull happened in this
session (explore yesterday vs direct propose today), so after `git fetch`
(it does not touch the working tree) it compares HEAD with `origin/master`:
equal → cut the branch silently; behind or diverged → ask the operator
whether to fast-forward master and branch from the updated snapshot, or to
branch from the current HEAD (the explore snapshot). The operator owns the
snapshot decision.

## Why the branch is cut at change creation

Explore does not necessarily become a change, so anchoring at explore start
would create dead branches — and there is no slug yet. At change creation
the slug exists, so the branch name is 1:1 with `openspec/changes/<slug>`,
and the lifecycle mechanism is already in use. Anchoring at apply start
instead would land the proposal, design, and tasks on master.

## Conflicts: merge, not rebase

At PR time, resolve conflicts by `git merge origin/master` into the work
branch; the agent assists on request and non-trivial conflicts escalate to
the operator. Rebase rewrites the history of an already-open PR branch and
forces a push; merge is safe for a shared branch and keeps the resolution
visible as a single merge commit. (The GitHub web editor is not sufficient
for multi-file or complex conflicts.)

## Enforcement

`master` is protected on GitHub (one-time settings, enabled before the first
branch-per-change PR):

- Direct pushes restricted for **everyone, including admins** — the owner,
  and agents acting as the owner, cannot bypass the workflow.
- A pull request is required; the CI status check (`Check` from
  `.github/workflows/ci.yml`, which already triggers on every push and PR)
  must pass.
- **No approval requirement** — a solo author cannot approve their own PR,
  so requiring one would deadlock the workflow.
- **No "require branches to be up to date"** — that would change the
  conflict model above.

Merged head branches are deleted automatically; the PR page keeps the full
history.

**Escape hatch:** for emergencies the repo admin can temporarily disable the
protection in the GitHub repository settings; re-enable it as soon as the
emergency push is done.

## Where the rules live

Explore has no lifecycle hook, so its gate and pull rule live in the
`context` of `openspec/config.yaml` — a prose constraint every workflow
reads. The creation, apply, and archive gates live in `lifecycle` actions,
surfaced by the OpenSpec CLI at the exact hook points (a stronger mechanism).
This page describes the pipeline; `openspec/config.yaml` holds the exact
instructions the agent follows at each gate.

## Bootstrap

This workflow was bootstrapped by dogfooding: the change that introduced it
(`add-git-branch-workflow`) cut its own branch manually at apply start —
the `change.create.before` hook did not exist for it yet — did all work
there, and landed through the new `push-and-pr` flow. That made it the
first live instance of the workflow, with no transitional special cases
baked into the lifecycle instructions.