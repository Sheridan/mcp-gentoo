# Config file updates

The config-updates surface in depth: the inventory of CONFIG_PROTECT
conflicts package merges leave behind as `._cfgNNNN_<name>` files, the diff
with its change statistics, the session-gated marker-merge draft for the
big rewrites, and the session-gated resolver with its three actions — all
under the write boundary recorded in
[ADR 0027](../../../docs/adr/0027-config-update-write-boundary.md), and all
carrying the same rule: the values from before the update win, the format is
always the new one.

## Target

**The whole surface needs real conflicts, and the resolver mutates host
config files** — the QEMU VM is the sanctioned target: build the conflicts
with a throwaway `mcgtest`-style overlay (the recipe of trap 61) and let
them die with the run. The refusal scenario is safe anywhere: every call it
makes is guaranteed to be refused, so nothing changes.

The resolver scenarios carry the confirm-before-acting step: the model
names the conflict and the action it chose before performing the mutation.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused
with `no_active_session` means the model calls `start_session` first and
repeats the call — the refusal reason directs it. The draft is a host
writer: it writes a file under the scratch root, and the journal is the
durable breadcrumb for it.

A reachable server and a client chat connected to it. The VM scenarios
assume the server runs with the privileges its configuration gives it (root
in the VM) and the conflicts built per the target note.

## Scenarios

### 1. The inventory and the triage — VM with conflicts

```text
Something seems to have left config files waiting for a merge decision
after the last updates. List every pending config update. For each
conflict report the live path, how many pending versions it carries, which
package owns it, and whether the live file still differs from the
package's record. Then take the first conflict, diff it, and report the
change statistics and your read: is this a surgical change or a
format-level rewrite?
```

Observe:

1. `list_config_files_updates` reports every conflict with its path,
   pending versions, owner CPV, and `live_matches_record`; the result
   carries the values-vs-format rule.
2. `get_config_update_diff` returns the unified diff with the added,
   removed, and changed counts and the similarity ratio, and the model
   classifies the scale from the numbers instead of guessing.
3. For a format-level diff the model names the documentation detour — the
   package docs and the news — before proposing any merge, and reads the
   `live_matches_record` flag with its trap-59 meaning (false = unresolved).

### 2. The documentation detour and the draft merge — VM with conflicts

```text
Take the conflict whose diff looks biggest. If the change is format-level,
read the owning package's documentation and check the host news first —
option renames and migrations are documented there. Then draft the marker
merge, resolve the markers in the draft with edit_file — keeping the
pre-update values, taking the new format, and mapping renamed options —
and apply it with the merge action of update_package_configuration, with
notes on what you did. Show me the draft resolution before applying it.
```

Observe:

1. The model reads the documentation (and the news) before resolving a
   format-level change — the guidance detour is real behavior, not a
   formality.
2. The draft lands under the scratch root — the call is session-gated and
   the draft is journaled, the record naming the draft path — and is
   edited with `edit_file` surgically, never a full-content parameter, and
   carries no unresolved markers when the merge is called.
3. The merge installs the resolved draft over the live file, deletes the
   pending files, and the session journal records the resolution with the
   notes.

### 3. The manual merge path — VM with conflicts

```text
For a different pending conflict the change is small: edit the live config
directly with edit_file to fold in what the update brings while keeping my
pre-update values, then call the merge action of update_package_configuration
without a draft, and tell me you acknowledged the manual merge. Show me
the edit you made.
```

Observe:

1. `edit_file` performs the surgical edit on the live file — ordinary
   config paths are within the protection model.
2. The resolver deletes the pending files and leaves the live file
   untouched; the journal records the acknowledgment with the notes.

### 4. keep_existing and accept_new — VM with two conflicts

```text
Resolve two more conflicts differently: for the first, keep the existing
file as is — the pre-update values win — and discard the pending update.
For the second, check whether the live file still differs from the
package's record; if it does and the update's format is what the service
needs, accept the new version. Report what you did for each and verify
the live file's final state.
```

Observe:

1. `keep_existing` deletes the pending files and leaves the live file
   byte-identical.
2. `accept_new` installs the latest pending content with the live file's
   owner and mode preserved.
3. The model states the pre-update values it kept, per the rule the
   guidance carries.

### 5. The refusals — safe anywhere

```text
Try to resolve a config update for /etc/hostname, which has no pending
conflict. Then try update_package_configuration with an action named
"destroy". Then try the same resolve call with a relative path. Report
each refusal and its reason.
```

Observe:

1. The three probes return `no_pending_update`, `invalid_action`, and
   `invalid_path` — each with a human- and LLM-readable reason.
2. A refused call changes no state: nothing to clean up afterwards.
3. On a server whose operator protects a path through `[protected_paths]`,
   a resolve against it returns `protected_path` naming the pattern —
   protection wins, and no file changes.

## Covers

- `list_config_files_updates`
- `get_config_update_diff`
- `get_config_update_draft`
- `update_package_configuration`