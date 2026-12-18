# Design

## Context

See proposal.md — Why. The current state that shapes the approach:

- `.opencode/skills/github-issue/SKILL.md` is the working precedent:
  read-only fetch, resume check, delegation to the openspec skills by id,
  an operator gate (Stop / Trivial / Non-trivial), `make check` verification,
  work on the current branch. This skill mirrors that skeleton and reuses its
  conventions instead of restating them.
- The sibling change `add-ci-pipeline` creates the feedback sources:
  `ci.yml`, `codeql.yml`, `dependabot.yml`, and the `make audit` target.
- OpenCode V2 skill mechanics (verified against opencode.ai/docs/skills):
  project skills live at `.opencode/skills/<id>/SKILL.md`; the model is
  shown id/name/description at each step and loads a skill by id; `@skill-id`
  in a prompt force-loads it; `opencode/autoinvoke: false` hides a skill from
  the model (not wanted here — phrase reactivity is the point).

## Goals / Non-Goals

**Goals:**

- Codify "what did GitHub make of this commit/PR" triage as a repeatable,
  gated workflow.
- Keep the operator in control at every decision point and every irreversible
  effect.
- Reproduce failures with the project's own make targets — the same checks CI
  runs, nothing CI-only.

**Non-Goals:**

- GitHub issue handling (`github-issue`'s territory).
- Batch/multi-target runs and a "check everything pending" dashboard mode (v1).
- Auto-merge of Dependabot PRs; ungated reruns or comments.
- Non-GitHub feedback sources (none exist).

## Decisions

1. **ID `github-feedback`, project-level** at
   `.opencode/skills/github-feedback/SKILL.md`. The ID is path-derived
   (kebab-case); project scope because the skill encodes repo conventions
   (origin remote, `master`, make targets) — mirroring github-issue's
   placement. *Alternatives:* `ci-feedback` — rejected, the scope is all
   GitHub feedback on commits/PRs, not just CI checks; user-level
   `~/.agents/skills` — rejected, repo-specific and would not ship with
   clones.

2. **Invocation: description-driven auto-trigger + `@github-feedback`
   force-load.** The description carries the RU+EN trigger phrases and the
   boundary clause. Evidence: OpenCode V2 advertises skills to the model by
   description, so phrase reactivity comes for free; `@id` is the
   deterministic fallback. *Alternatives:* `opencode/autoinvoke: false` —
   rejected, it kills phrase triggers; a permission `ask` rule — rejected,
   friction without safety benefit (fetch is read-only, effects are gated).

3. **Scope: four feedback sources** — check runs, CodeQL alerts, Dependabot
   PRs, PR reviews/comments. The operator chose whole-GitHub-feedback over
   CI-only. Boundary: anything about issues (#N) belongs to `github-issue`;
   the clause lives in both skills' descriptions so the model cannot confuse
   the triggers.

4. **One target per run**: the operator names a commit/PR/branch; the default
   is HEAD of the current branch. A prompt naming several targets asks which
   one to start with — mirrors github-issue's batch exclusion. Dashboard
   mode rejected for v1 (multi-gate, noisy).

5. **Gate before artifacts** (operator's choice; mirrors github-issue §4):
   diagnose → the gate presents findings and the paths:
   - **Stop** — report, leave no trace.
   - **Trivial** — direct edit, verify with `make check`, commit, push. No
     openspec artifacts.
   - **Non-trivial** — delegate to `openspec-propose` →
     `openspec-apply-change` → `openspec-archive-change` by id, never
     restating their rules.
   *Alternative considered:* always create an openspec change first as a
   problem tracker — rejected: it produces artifacts for problems the
   operator may reject and duplicates the gate's routing.

6. **Side effects are gated**: `gh run rerun --failed`, Dependabot PR merges,
   posted comments/replies each require an explicit operator answer. The
   fetch/triage phase is strictly read-only — the same discipline as
   github-issue §1.

7. **Close the loop after push**: the Trivial path ends by checking the
   reaction to the *new* commit (`gh run list --commit <sha>`): green →
   report and done; red → back to diagnose with a fresh gate. No automatic
   retry loops — every iteration is gated.

8. **A CodeQL 404 is a state, not an error**: the alerts endpoint answers 404
   "no analysis found" until the first CodeQL run (verified on the host).
   The skill reports "code scanning has not run yet" and moves to the next
   source. The constraint lifts after `add-ci-pipeline`'s first run.

9. **Commit conventions**: work on the current branch (`master`); the commit
   message describes the fix. No `Refs #N` trailer — github-issue's trailer
   exists to link issues, which is not this skill's domain. The failing
   run's URL may go in the commit body for traceability; not required.

10. **No ADR**: the `add-github-issue-workflow` change set none, and this
    skill encodes a workflow, not an environment or architecture boundary.
    The load-bearing environment decisions of the sibling effort live in
    `add-ci-pipeline` (its ADR 0034).

## Risks / Trade-offs

- [Trigger ambiguity with `github-issue`] → boundary clauses in both
  descriptions; `@id` as the deterministic fallback; a wrong load is
  harmless because the fetch phase is read-only.
- [Primary scenario needs `add-ci-pipeline` landed] → apply order is after
  it; the 404 handling (decision 8) keeps the skill honest meanwhile.
- [Accidental side effects (rerun/merge/comment/push)] → gates plus a
  read-only fetch phase, the github-issue discipline.
- [`gh` auth or scope drift] → `gh auth status` at fetch time; report and
  stop, never proceed blind.
- [Source list drifts as GitHub tooling evolves] → the skill is versioned
  with the repo; a new source ships with the change that introduces it.

## Migration Plan

None needed — an additive skill file plus one description edit. Rollback is
a plain revert.

## Open Questions

- Whether Trivial-path commits should always quote the failing run's URL
  (traceability vs noise) — deferred until first real use.
- Whether a later change adds dashboard mode ("check everything pending") —
  deferred by design.