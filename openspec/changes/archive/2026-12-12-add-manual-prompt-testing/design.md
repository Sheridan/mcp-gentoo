# Design

## Context

See proposal.md — Why. The constraints that shape the approach:

- The registry is already importable without Gentoo or Portage: each tool module
  exposes `TOOL_NAME`/`TOOL_NAMES`, and `tests/unit/test_server.py` enumerates
  all 45 names across the 11 modules. The coverage test can import the same
  constants (unit tests stay Gentoo-free, per the project rule).
- There is no server-side read-only mode (`auth.py`, `docs/access.md`: binary
  access), and `/tmp` carries no special status in the protection model
  (`path_protection.py`). The read-only tier is therefore prompt discipline +
  operator checklist, not an enforced boundary.
- Prompts are pasted into an LLM chat by a human; nothing executes them
  mechanically. The only mechanically checkable property is the mapping
  prompt ↔ tool registry.
- The target server is the operator's choice (host `make sudo_run`, the QEMU
  VM, anything else); this change provides no execution infrastructure.

## Goals / Non-Goals

**Goals:**

- A prompt set an operator can run top-to-bottom: one global tour, one
  read-only run, one detailed file per tool module.
- A mechanical contract that fails `make check` when the tool registry and the
  prompt set drift apart in either direction (new tool uncovered, stale name
  left behind, read-only list wrong).
- A planning rule in `openspec/config.yaml` so future tool changes are told —
  at tasks-writing time — to update the prompts.

**Non-Goals:**

- No execution infrastructure, no Makefile targets, no server code.
- No mechanical verification of prompt *quality* or of LLM behaviour — the
  test checks names, not prose, and never runs a prompt.
- No Russian prompt text; English throughout (repo doc convention).
- No ADR: the change introduces no load-bearing environment or architecture
  decision — no new system behaviour, environment constraint, or convention.
  The decisions below are test-harness internals; the operator-facing
  semantics (read-only definition, cleanup policy) live in
  `tests/prompts/README.md`, where operators read them.

## Decisions

### 1. File layout: two tour files + one group file per tool module

```
tests/prompts/
  README.md                  operator guide (not a prompt; no Covers)
  global.md                  tour of every registered tool
  read-only.md               read-only tier (definition below)
  groups/
    package-inspection.md    inspect_package
    package-search.md        search_packages
    package-files.md         list_package_files
    portage-environment.md   get_portage_environment
    package-dependencies.md  5 tools
    use-flags.md             4 tools
    host-information.md      5 tools
    package-sets.md          6 tools (2 read, 4 write)
    repositories.md          8 tools (4 read, 4 write)
    filesystem-tools.md      11 tools (4 read, 7 write)
    file-search.md           2 tools
```

One-to-one module↔file makes "which file does a new tool belong to?" a lookup,
not a judgement call, and lets the coverage test map registry names to files
mechanically. *Alternative considered:* merging the four single-tool modules
into one "package basics" file — rejected: it breaks the 1:1 mapping the test
relies on and hides the module boundary operators would need when a tool moves.

### 2. Prompt file anatomy

Every prompt file (global, read-only, each group) carries, in order:

1. **Purpose** — what the run demonstrates;
2. **Target guidance** — read-only tiers: any server; write tiers: a
   disposable target is required (the QEMU VM is the sanctioned one);
3. **Prerequisites** — server reachable, token, nothing else;
4. **Scenarios** — natural user tasks, each with the paste-ready prompt in a
   fenced block and a "what to observe" checklist (expected tool calls,
   expected `status`/`reason` values, error paths);
5. **Covers** — the machine-readable tool list (decision 3);
6. **Cleanup** — write tiers only: what to restore/delete afterwards.

Prompts are natural tasks ("why is `dev-libs/libev` installed?"), never
tool-API scripts: the point of a manual run is to see whether the server's
descriptions and responses steer a real model, which scripted calls would
bypass. Write scenarios include a confirm-the-plan step: the prompt tells the
model to list the mutations it intends before performing them.

### 3. The `Covers:` block — the single parseable surface

```
## Covers

- `inspect_package`
- `search_packages`
```

A visible section (operators and reviewers see coverage; a new tool's absence
is visible in review, not just in a failing test), one backtick-quoted tool
name per line, parsed by scanning lines under the heading until the next
heading. *Alternatives considered:* YAML front matter — rejected: invisible
to a casual reader and needs a parser; HTML comments — rejected: invisible in
rendered review, weakening the human half of the rule; scraping prose for
backticked names — rejected: prose mentions would create false coverage and
false staleness. Only the Covers block is parsed; nothing else in a prompt
file is machine-read.

### 4. The coverage contract (`tests/unit/test_prompt_coverage.py`)

Registry = the union of the modules' `TOOL_NAMES` (imported, same pattern as
`test_server.py`). Group file per module via an explicit dict in the test
(`package_info` → `groups/package-inspection.md`, …). Five checks:

- **C1 no stale names** — every name in any Covers block is a registered tool.
- **C2 no gaps** — the union of all Covers blocks ⊇ the registry.
- **C3 per-module** — every tool of a module appears in that module's group
  file (a tool added to `global.md` alone still fails: it must live in its
  module file too).
- **C4 global totality** — `global.md` Covers equals the registry exactly
  (the user-facing rule "global covers all tools", made mechanical).
- **C5 read-only exactness** — `read-only.md` Covers equals the registry minus
  the 15 write tools (`create_set`, `delete_set`, `add_to_set`,
  `remove_from_set`, `add_repository`, `add_repository_from_url`,
  `remove_repository`, `sync_repository`, `create_path`, `edit_file`,
  `delete_path`, `rename_path`, `copy_path`, `chown_path`, `chmod_path`),
  hardcoded as a tuple in the test with a comment pointing at the sources
  (annotations on the filesystem capability; the write-boundary docs for
  sets/repositories).

C5 is equality in both directions on purpose: a new read-only tool that is
not added to `read-only.md` fails; a new write tool forces the developer to
add it to the test's write tuple (an explicit, visible decision) and *not* to
the read-only prompt. *Alternative considered:* deriving writes from tool
annotations — rejected: annotations exist only on the filesystem capability,
so sets/repositories writes would have no mechanical source anyway, and a
half-derivation is worse than one honest tuple.

### 5. The read-only tier's `/tmp` sandbox and safe probes

The read-only prompt defines the sandbox convention: the model creates
`/tmp/mcp-gentoo-manual-<run-id>/` with `create_path` and confines every
mutation to it, cleaning up with `delete_path` at the end (cleanup doubles as
a dogfooded mutation exercise). Protection probes are allowed because a
refused mutation changes no state — they target only *guaranteed* refusals:
`delete_path /etc/passwd` (built-in pattern) and a create directly under `/`
(root-directory rule), both expected to return `protected_path` with the
naming rule. Unprotected paths (`/etc/foo`) are never probed — a create there
would succeed and mutate.

### 6. The planning rule lives in `openspec/config.yaml` → `rules.tasks`

Two entries appended to the existing `rules.tasks`:

- a change that **adds, renames, or removes** an MCP tool SHALL include a task
  to review and update `tests/prompts/` (Covers blocks and prompt text) —
  verification: `tests/unit/test_prompt_coverage.py`;
- a change that **alters a tool's arguments or response contract** SHOULD
  include the same review task (names stay valid while prompts go stale).

*Alternative considered:* AGENTS.md — rejected: it is pointers, not rules (its
own header says so), and per-artifact rules already live in `config.yaml`.
This mirrors the CONFIG RULE pattern already drafted in `todo-tmp.md` for the
tool-table consistency check.

## Risks / Trade-offs

- **[Prompts rot without changing names]** — a tool's arguments or response
  shape change; Covers still passes. → The SHOULD rule (decision 6) fires at
  planning time; the review checklist in each group file names the statuses
  and fields a run must show, so drift is visible to the operator.
- **[The C5 write tuple is a second source of truth]** — it can disagree with
  the real write set. → It fails loudly in both directions (a new write tool
  breaks C5 until classified); the test comment names the authoritative docs.
- **[LLM non-determinism]** — two runs of the same prompt differ. → Inherent
  to the tier's purpose; checklists describe observable behaviour (which tools
  were called, which statuses returned), never exact transcript text.
- **[Operator runs a write tier against a live machine]** — → README and every
  write group file state the disposable-target requirement; write prompts
  include the confirm-the-plan step so the mutations are visible before they
  happen.
- **[Test false positives from prose]** — none by construction: only the
  Covers block is parsed (decision 3).

## Migration Plan

None — no deployment, no runtime state. Rollback is deletion of
`tests/prompts/`, the test file, the two config rules, and the README section.