---
name: GitHub Issue Workflow
description: 'Orchestrate the GitHub issue workflow end to end — fetch, triage, explore, operator gate, implement, verify, link, close. Use when the user asks to work on, analyze, or study a GitHub issue by number — "GitHub issue #N", "issue #N", "ишью #N", "разбери issue #N", "изучи issue #N". One trigger handles exactly one issue. Boundary: GitHub issues (#N) only — what GitHub made of commits/PRs (check runs, CodeQL alerts, Dependabot PRs, reviews) belongs to the github-feedback skill.'
---

# GitHub Issue Workflow

One natural-language trigger ("GitHub issue #N", "issue #N", "ишью #N",
"разбери/изучи issue #N") starts the full issue workflow for exactly one
issue. The operator stays in control at every point where the workflow makes
a decision or causes an irreversible effect. The skill is advertised by its
frontmatter `description` and loads on a matching prompt; it can also be
force-loaded by mentioning `@github-issue`.

This skill owns only what is issue-specific — fetch/triage, the gates,
linking, closing. It delegates planning to the openspec skills by id
(`openspec-explore`, `openspec-propose`, `openspec-apply-change`,
`openspec-archive-change`) and never restates them; those skills carry the
project's planning conventions and evolve independently.

Batch prompts ("разбери #5 и #6") are out of scope for v1: handle one issue
per run; if the prompt names several, ask the operator which one to start
with. Concurrent sessions on the same issue are likewise out of scope — the
`Refs` trailers keep the history honest even if two sessions overlap.

## 1. Fetch and triage (read-only)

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
proceed blind. The read-only phase cannot cause harm; a wrong load is
harmless because the operator can abort at any gate.

Fetch the issue with its comments:

```sh
gh issue view <N> --comments
```

**If the issue is closed**, report and stop — do not reopen, comment on, or
start any work:

- **who closed it and when** — the timeline's `closed` event (`actor`,
  `created_at`); `gh issue view --json` exposes `state`, `closedAt`, and
  `stateReason` but not the closer:

  ```sh
  gh api repos/<owner>/<repo>/issues/<N>/timeline \
    --jq '.[] | select(.event=="closed") | {actor: .actor.login, created_at}'
  ```

- **why** — the closing comment (from `gh issue view <N> --comments`);
- **the linked commits and PRs** — `closedByPullRequestsReferences` from
  `gh issue view <N> --json`, plus the timeline's `referenced` and
  `cross-referenced` events.

**If the issue is open**, check its blocking relationships before anything
else:

```sh
gh issue view <N> --json blockedBy,blocking
```

Surface any open blocker to the operator at the gate in section 4; never
silently start blocked work.

## 2. Resume, don't duplicate

Before planning new work, check whether an in-flight openspec change already
works on this issue:

```sh
openspec list --json
grep -rn "#<N>" openspec/changes/*/proposal.md openspec/changes/*/tasks.md
```

Search in-flight changes only — never `openspec/changes/archive/`. A grep
hit is a candidate, not proof: read the matched change's proposal and
confirm it actually implements the issue. A change that merely mentions
the number — a tooling change documenting the workflow, a dry-run task
description — is not a resume target. When a change genuinely works on the
issue, resume it through its apply workflow instead of creating a duplicate.

## 3. Explore

Delegate the in-depth analysis to the `openspec-explore` skill against the
live codebase: is the issue still valid, what is the real scope, what is
already done, what are the risks. Load that skill by id and follow it; its
no-implementation guardrails apply.

## 4. Operator gate

Present the explore findings, any blocking relationships, and the resume
check result, then offer exactly three choices and wait for the operator's
answer:

- **Defer** — ask for a short reason, post it as an issue comment, and stop:

  ```sh
  gh issue comment <N> --body "Deferred: <reason>"
  ```

  The comment is the record of the decision. The issue is the source of
  truth (no second ledger), so the next «разбери #N» must not re-litigate
  the same question.
- **Stop** — stop. Make no changes and leave no trace on the issue.
- **Continue** — propose a path by scale and let the operator confirm it
  before any work starts:
  - **Non-trivial work** → a full openspec change: delegate to
    `openspec-propose`, then `openspec-apply-change`, then
    `openspec-archive-change`.
  - **Trivial fix** → direct edit, verify, commit, push. No openspec
    artifacts; this path commits and pushes itself, because the openspec
    lifecycle only fires on archive.

The operator's gate answer records the path decision. The direct-fix path
skips design review by the operator's explicit choice, and its verification
is identical to the openspec path (section 6).

## 5. Work conventions

- Work happens on the current branch (`master` in this repository); there is
  no branch-per-issue in v1.
- **Every commit produced for the issue carries a `Refs #<N>` trailer** in
  its message, so GitHub records a cross-reference for each one —
  intermediate commits included, not just the archive or final commit.
- **Never** use `Closes #<N>` / `Fixes #<N>` in a commit message: closing
  keywords fire on push to the default branch and would close the issue
  before verification and before the operator sees the final state. Closing
  is explicit (section 7).

## 6. Verify

- `make check` must be green (lint, types, unit tests, doctor).
- When runtime behaviour is touched, also run the QEMU integration tier
  (`make qemu_test`) — precedent: issue #1.

## 7. Commit, push, close — in this order

1. Land the work. On the openspec path the archive lifecycle commits and
   pushes the archived change automatically; on the direct path, commit
   (with the `Refs #<N>` trailer) and push yourself.
2. The closing step runs **only after the push succeeds**. If the push
   fails, stop and report — never close the issue on unpushed work.
3. Re-check the issue state immediately before closing
   (`gh issue view <N> --json state`); if it was closed or edited externally
   mid-flight, report instead of forcing.
4. Close explicitly with a verification summary:

   ```sh
   gh issue close <N> --comment "<what was done, where, and how it was verified>"
   ```

   The summary follows the issue #1 format: what changed, in which modules
   or files, and the verification evidence (test counts, tiers passed).