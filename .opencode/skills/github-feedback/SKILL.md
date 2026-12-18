---
name: GitHub Feedback Triage
description: 'Triage what GitHub made of a commit or PR — check runs, CodeQL alerts, Dependabot PRs, PR reviews — read-only fetch, local diagnosis, operator gate before any side effect. Use when the operator reports or asks about GitHub feedback on commits or PRs — "github lint не прошёл", "CI упал", "проверь реакцию на коммит", "CI failed", "checks failed". One target per run. Boundary: GitHub issues (#N) are github-issue''s territory, merge requests are github-merge''s — not this skill''s.'
---

# GitHub Feedback Triage

One natural-language trigger («github lint не прошёл», «CI упал», «проверь
реакцию на коммит», «CI failed», «checks failed») starts a feedback-triage
workflow for exactly one target — a commit, a PR, or a branch. The operator
stays in control at every point where the workflow makes a decision or causes
an irreversible effect. The skill is advertised by its frontmatter
`description` and loads on a matching prompt; it can also be force-loaded by
mentioning `@github-feedback`.

This skill owns only what is feedback-specific — fetch, resume check,
diagnosis, the gate. It delegates planning to the openspec skills by id
(`openspec-propose`, `openspec-apply-change`, `openspec-archive-change`) and
never restates them; those skills carry the project's planning conventions
and evolve independently.

Boundary: GitHub issues (#N) belong to the `github-issue` skill, and merge
requests belong to the `github-merge` skill — a matching prompt loads that
one instead.

One target per run: batch prompts are out of scope for v1; if the prompt
names several targets, ask the operator which one to start with.

## 1. Fetch (read-only)

Resolve the repository from the remote — never assume it:

```sh
git remote get-url origin    # e.g. git@github.com:Sheridan/mcp-gentoo.git
```

If there is no `origin`, or the remote is ambiguous, ask the operator which
repository to work against. Then verify `gh` authentication:

```sh
gh auth status
```

If it fails or lacks `repo` scope, report the output and stop — never proceed
blind. The fetch phase is strictly read-only; a wrong load is harmless
because the operator can abort at any gate.

Resolve the target: a named commit, PR, or branch; the default is HEAD of
the current branch (`git rev-parse HEAD`). For a PR, take its head SHA
(`gh pr view <N> --json headRefOid`) so every source below can be queried by
commit.

Collect from four sources:

### 1.1 Check runs

```sh
gh run list --commit <sha>                            # runs for the target
gh run view <run-id> --log-failed                     # failure logs
gh api repos/<owner>/<repo>/commits/<sha>/check-runs  # per-check status
```

### 1.2 CodeQL alerts

```sh
gh api repos/<owner>/<repo>/code-scanning/alerts
```

A 404 "no analysis found" is a state, not an error: report "code scanning
has not run yet" and move to the next source. The source becomes live only
after the first CodeQL run completes.

### 1.3 Dependabot PRs

```sh
gh pr list --author app/dependabot
```

### 1.4 PR reviews and comments

When the target is (or belongs to) a PR:

```sh
gh pr view <N> --comments
```

## 2. Resume, don't duplicate

Before planning new work, check whether an in-flight openspec change already
works on the same failure:

```sh
openspec list --json
grep -rn "<failing check name or sha>" openspec/changes/*/proposal.md \
  openspec/changes/*/tasks.md
```

Search in-flight changes only — never `openspec/changes/archive/`. A grep
hit is a candidate, not proof: read the matched change's proposal and confirm
it actually addresses the same failure. When a change genuinely works on it,
resume it through its apply workflow instead of creating a duplicate.

## 3. Diagnose

Classify the failure, then reproduce it locally with the project's own make
targets — the same checks CI runs, nothing CI-only:

- **code** — the failure reproduces locally. Reproduce with the target that
  matches the failed CI step: `make lint`, `make typecheck`,
  `make test-unit`; dependency audit: `make audit` (needs network).
- **infra flake** — passes locally; the failure looks environmental (runner,
  network). A rerun is the candidate — but it is a side effect, gated in
  section 4.
- **CI config** — the workflow definition itself is wrong (steps, action
  pins, permissions). Read `.github/workflows/`; a local make run cannot
  reproduce it.

Report the classification with its evidence: which source failed, the failed
step's log line, and the local reproduction result.

## 4. Operator gate

Present the findings — failing sources, classification, reproduction
evidence, resume-check result — then offer exactly three choices and wait
for the operator's answer:

- **Stop** — report, leave no trace.
- **Trivial** — direct edit, verify with `make check`, commit, push (the
  commit conventions below). No openspec artifacts; this path commits and
  pushes itself, because the openspec lifecycle only fires on archive.
- **Non-trivial** — a full openspec change: delegate to `openspec-propose`,
  then `openspec-apply-change`, then `openspec-archive-change` by id.

Every side effect sits behind its own explicit operator answer and is never
performed as part of either path without asking:

```sh
gh run rerun <run-id> --failed         # infra-flake retry
gh pr merge <N> ...                    # Dependabot PRs — never auto-merge; merging delegates to the github-merge skill, still gated by the operator answer
gh pr comment <N> ...                  # posted replies
```

## 5. Close the loop after push

The Trivial path ends by checking the reaction to the *new* commit:

```sh
git push
gh run list --commit <new-sha>
```

- Green → report and done.
- Red → back to section 3 with a fresh gate. No automatic retry loops —
  every iteration is gated.

## Commit conventions

- Work happens on the current branch (`master` in this repository).
- The commit message describes the fix. No `Refs #N` trailer — that trailer
  links issues, which is `github-issue`'s domain.
- The failing run's URL may go in the commit body for traceability; not
  required.