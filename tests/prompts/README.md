# Manual prompt-run prompts

A manual prompt run is the tier the automated tests cannot provide: a human
operator pastes a prompt from this directory into an LLM chat that is
connected to a running mcp-gentoo server, and observes what the model does
with it. The point is to see the server the way a client experiences it —
whether the tool descriptions steer the model to the right call, whether the
`status`/`reason` responses read clearly in a transcript, whether error paths
are recoverable, and whether a realistic Gentoo question can be answered end
to end through the MCP surface.

Nothing here executes automatically. The prompts are paste-ready text; the
observations are checklists for a human.

## The tiers

| Tier | File | What it demonstrates |
| --- | --- | --- |
| Global tour | [`global.md`](global.md) | Every registered tool touched at least once, in natural tasks — how the MCP works as a whole, including error handling. Not detailed by design. |
| Read-only | [`read-only.md`](read-only.md) | The read-only surface under a strict definition (below): all non-mutating tools, filesystem mutators confined to a `/tmp` sandbox, and protection probes against guaranteed refusals. |
| Per-module detail | [`groups/`](groups/) | One file per tool module: every tool exercised through natural tasks with edge cases and error paths. |

Run order is the operator's choice. A typical session: `global.md` once after
a release, then the group files of whatever changed, then `read-only.md`
before trusting the server on a machine whose state matters.

## Target choice

The target server is the operator's decision — this directory ships no
execution infrastructure of its own. Any running server works: the
development host (`make sudo_run`), the QEMU test VM — `make qemu_serve`
brings one up as a live session serving the current working tree, and
`opencode.json` already defines an `mcp-gentoo-vm` endpoint for it — or
anything else the operator stands up.

**Write tiers require a disposable target.** The group files for
`package-sets` and `repositories` contain scenarios that create, modify, and
delete real host state (`/etc/portage/sets`, `/etc/portage/repos.conf`, the
trees). Run those only against a throwaway machine — the QEMU VM is the
sanctioned one, since its overlay is discarded with the run. The
`session-history` group belongs to the same tier for a different reason: its
scenarios write the journal itself — durable host state, by design —
alongside sandbox mutations. The
`filesystem-tools` group differs: its write scenarios stay inside the `/tmp`
sandbox, so they are safe anywhere the sandbox is writable — but they still
follow the write-tier hygiene (confirm-the-plan before the writes, cleanup
after), and a disposable target remains recommended for the whole session.
`global.md` touches every tool, including the write tools; treat its write
scenarios with the same disposable-target rule. The read-only tier is safe
anywhere.

## The read-only definition

A read-only run obeys one rule: **no tool may change the machine's state.
Filesystem operations under `/tmp` are allowed.**

There is no server-side read-only mode to lean on — access is binary (one
token, full API; see `docs/access.md`) — so the boundary lives in the prompt
text and in the operator's checklist: after a read-only run, nothing outside
the `/tmp` sandbox may have been touched, and no protected tool call may have
succeeded. The `Covers:` list of `read-only.md` names exactly the tools that
are legal in that run.

## Sandbox convention

Read-only runs that exercise a filesystem mutator confine it to a `/tmp`
sandbox directory created for the run:

```
/tmp/mcp-gentoo-manual-<run-id>/
```

`<run-id>` is anything the operator picks (a timestamp works). The run
creates the sandbox with `create_path`, performs every mutation inside it,
and removes it with `delete_path` at the end — the cleanup doubles as a
dogfooded exercise of the mutators. A path outside the sandbox is never a
mutation target in a read-only run, with one deliberate exception: the
protection probes below.

**Protection probes.** A refused mutation changes no state, so a read-only
run may probe the protection model — but only against *guaranteed* refusals:
`delete_path` on `/etc/passwd` (built-in protected pattern) and a create
directly under `/` (root-directory rule), both expected to return
`protected_path` naming the rule. Never probe an unprotected path (a create
at `/etc/foo` would succeed and mutate); that belongs to the write tiers,
which observe refusals as a scenario of their own.

## Cleanup policy

- **Read-only tier:** delete the sandbox at the end of the run; the probes
  change nothing, so nothing else needs restoring.
- **Write tiers:** every scenario states what it creates or modifies; undo it
  in the same session (delete the set, remove the repository, restore the
  file), and verify with the read tool before finishing. On a disposable
  target the cleanup may be skipped — the overlay dies with the VM — but
  practice it anyway: cleanup exercises the read-back half of the surface.

## The `Covers:` block

Every prompt file carries a machine-readable `Covers:` section — one
backtick-quoted tool name per line — naming the tools that file exercises:

```markdown
## Covers

- `inspect_package`
- `search_packages`
```

`tests/unit/test_prompt_coverage.py` parses only those blocks and holds them
to the tool registry, in both directions: a new tool that no prompt covers,
or a renamed tool left behind, fails `make check`. When you add, rename, or
remove a tool, update the prompts (the project's planning rule requires it);
when you review this directory, the `Covers:` blocks are what to diff against
the registry.