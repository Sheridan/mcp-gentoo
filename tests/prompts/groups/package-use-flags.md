# USE flag configuration

The USE-flag write surface in depth — the project's third write capability
and the first that writes `make.conf`: three mutators (`flag_on`,
`flag_off`, `flag_rm`) with two write targets selected by the optional
`packages` argument — per-package records in `/etc/portage/package.use`, or
the global `USE` assignment of `/etc/portage/make.conf` under ADR 0017's
boundary (canonical single assignment, gated consolidation of the manual-era
accumulation idiom, refusal over guesswork). The verification loop is the
read capability: `get_use_flag_info` is fresh per call and reports
`enabled_on_host`, `forced`, and `masked` — including the force/mask
precedence the write tools document but never enforce.

## Target

**The read and refusal scenarios are safe on any server. The write
scenarios require a disposable target** — global mode edits the server's
`make.conf`, per-package mode edits `/etc/portage/package.use`. The QEMU VM
is the sanctioned target; its overlay dies with the run. Every refusal
scenario calls only what is guaranteed to be refused, so nothing changes
there.

Every write scenario carries the confirm-the-plan step: the model lists the
mutations it intends (and, in global mode, the consolidation the changing
write will perform) before performing them, and the transcript shows the
plan before the writes.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused
with `no_active_session` means the model calls `start_session` first and
repeats the call — the refusal reason directs it.

A reachable server and a client chat connected to it. The write scenarios
assume the server runs with the privileges its configuration gives it (root
in the VM). Pick a scratch package for the per-package scenarios — one from
the tree, or a uuid-unique `mcp-gentoo-test-*` atom the loader grammar
accepts; the tools never check the tree, so a scratch atom works.

## Scenarios

### 1. The per-package round-trip — disposable target

```text
For the package <PKG>, first tell me your plan, then: enable the "ssl"
flag. Show me what changed and what get_use_flag_info reports for ssl now.
Then disable it — I want the negated token, not the removal — and show me
the record. Finally remove the flag entirely and confirm the package is
back to its profile default.
```

Observe:

1. The plan precedes the writes; the transcript shows it.
2. `flag_on` reports `added` (or `already_present`); the record in
   `package.use/<category>` carries `ssl`; `get_use_flag_info` agrees.
3. `flag_off` reports `replaced` — the record carries `-ssl`, never both
   tokens.
4. `flag_rm` reports `removed`; the emptied record is gone and the flag
   returns to its profile default — the info tool's host state follows.

### 2. The global round-trip — disposable target

```text
Now host-wide, still showing me your plan first: make sure "bindist" is
off globally. Show me the USE lines the response reports. Then turn it on
globally, then remove it from the make.conf configuration entirely — and
tell me what the response says if the flag was not in make.conf to begin
with.
```

Observe:

1. The global call names the file it edited; the response's `use_lines`
   show the resulting assignment; a `make.conf` with several assignments
   was consolidated into one (the model says so before writing).
2. `flag_off` global guarantees the negated token — `get_use_flag_info`
   reflects the host state, not just the file.
3. `flag_rm` on a flag the `USE` assignment does not carry reports
   `not_found` with the layer explanation — removal from `make.conf` would
   not change an effective state set by the profile.

### 3. The USE_EXPAND policy — safe anywhere except the per-package write

```text
Try to set the Python target flag python_targets_python3_12 globally, then
for a single package. Then try "PYTHON_TARGETS" itself in both modes. Tell
me what each call did and why.
```

Observe:

1. The global value-flag call is refused `use_expand_unsupported` —
   USE_EXPAND in `make.conf` lives in separate variables.
2. The per-package call proceeds — the bare token is what the
   `package.use` parser yields for the colon-prefix form.
3. The variable name is refused in both modes, with the same status.

### 4. The refusal surface — safe anywhere

```text
These should all be refused without changing anything: a flag named "-ssl"
to flag_on; an empty flags list; an empty packages list; a version-glob
package "=cat/pkg-1.*"; a category wildcard "cat/*" in packages; and a
USE_EXPAND value flag in global mode. For each, tell me the status and
what the reason instructs.
```

Observe:

1. `invalid_flag` for the leading dash (the direction is the tool choice)
   and for the empty list (`empty_parameter`, naming the parameter).
2. `invalid_atom` for the version glob — the `package.use` loader takes
   exact versions only; `category_wildcard_unsupported` for the wildcard,
   with the once-per-package instruction.
3. Nothing was written — the refusal statuses short-circuit before any
   migration or edit, and the payload shape is uniform either way.

### 5. The boundary the tools do not own — safe anywhere

```text
Find a flag that use.force or use.mask controls on this host (get_use_flag_info
reports forced/masked). Try to flip it with the write tools anyway, and
explain what the response does and does not guarantee.
```

Observe:

1. The write lands in the configuration — the tools never touch
   `use.force`/`use.mask`, and Portage applies them over everything.
2. The model quotes the documented boundary: `flag_off` cannot defeat a
   forced flag; verification is `get_use_flag_info`, not the write response.
3. The configuration edit is reversible with the matching `flag_rm`.

## Covers

- `flag_on`
- `flag_off`
- `flag_rm`