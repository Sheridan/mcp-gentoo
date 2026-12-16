# Design

## Context

See proposal.md — Why. The state of the ground this design builds on:

- **The mechanism is verified, the details are half-verified.** Trap 51 and the
  `r6-conf*`/`r7-conf*`/`r8-bg.log` captures prove on the stand (Portage 3.0.83): a
  merge over a modified CONFIG_PROTECT file writes the new content to `._cfg0000_<name>`
  beside the live file, keeps the live file, prints the `* IMPORTANT: config file
  '<path>' needs updating.` notice, and exits 0. The mechanism details beyond the notice
  — `portage.util.new_protect_filename` (version numbering, reuse on equal md5),
  `portage.util.find_updated_config_files` (the scan etc-update-style tools mirror),
  `lib/_emerge/chk_updated_cfg_files.py` (emerge's own end-of-run state scan producing
  the notice), `vartree._protect` (confmem written by Portage at merge time), and
  `bin/etc-update` (the replace/keep/merge menu) — were read from the Portage master
  sources during exploration and get stand re-verification as research task 1.
- **The news-snapshot pattern exists.** Design decision 12 of `add-package-installation`
  closes every completed real install/update run with a post-success news snapshot taken
  through a replaceable seam (`_count_news`), whose failure degrades to `unavailable`
  and never fails the run. The config-updates snapshot is the same shape.
- **The protection model is narrower than `/etc`.** `BUILTIN_PROTECTED_PATHS` covers
  `/boot`, `/etc/passwd`, `/etc/shadow`, `/etc/group`, `/etc/gshadow` — ordinary config
  files are editable through the file tools unless the operator adds `[protected_paths]`
  patterns. This is why a full-content merge parameter was never needed and why the
  resolver creates no new write permission.
- **The scratch precedent exists.** Source extraction writes under `DEFAULT_SCRATCH_ROOT`
  (`/tmp/mcp-gentoo`), refuses a protected scratch root, carries a cleanup hint, and
  needs no session — scratch writes are not host mutations.
- **The write-boundary series exists.** ADR 0009 (sets, atomic I/O: tempfile, fsync,
  read-back, swap), 0010 (repositories), 0015 (news, rejected eselect for
  human-oriented output), 0017 (make.conf, sanctioned writer + boundary audit). This
  change adds the fifth; its ADR is a task (0027 at writing time).
- **Portage access is facade-only** (ADR 0003): CONFIG_PROTECT/CONFIG_PROTECT_MASK come
  from the settings snapshot through the typed layer, never from a raw import in a tool
  module.

## Goals / Non-Goals

**Goals:**

- Discover, inspect, draft, and resolve CONFIG_PROTECT `._cfg` conflicts through four
  tools plus a completed-run snapshot.
- Encode the resolution rule — values from before the update win, format is always the
  new one — and the documentation/news detour for format-level changes, at every
  conflict-facing touchpoint and in the specs.
- Record the resolver's write boundary in an ADR.

**Non-Goals:**

- No command execution on the host. Application-provided config validators
  (`nginx -t`, `sshd -t`, `visudo -c`, …) are deferred: the server has no exec tool
  (`toolchains` is version management), and adding one is a separate security decision.
  Recorded here so the idea survives without riding along.
- No three-way merge, no symlink resolution (honest refusal in v1), no confmem writes,
  no `etc-update` parity extras (`etc-update.special` skip patterns, "save update as
  example config", dialog modes).

## Decisions

### 1. State-based snapshot at completion, completed-only, runner-side

The snapshot scans CONFIG_PROTECT state once at the completed terminal state — the same
source of truth emerge's own `chk_updated_cfg_files` uses to print the notice — and
rides the runner's replaceable-seam pattern next to `_count_news`. Completed-only and
install/update-only per the operator decision; a failed or cancelled run leaves discovery
to `list_config_files_updates`, which sees conflicts from any origin, including ones
older than the daemon.

*Evidence:* `chk_updated_cfg_files` is a state scan, not merge tracking; the news
snapshot precedent (decision 12) fixes the seam, the `unavailable` degradation, and the
uninstall/pretend exclusions (ADR 0025's "unmerge changes no tree" reasoning).

*Alternatives:* parsing the `needs updating` notice from emerge output (misses
pre-existing conflicts, duplicates state, couples the snapshot to the marker
vocabulary); snapshotting every terminal state (rejected by the operator — completed
only).

### 2. Own glob scanner over `portage.util.find_updated_config_files`

The scanner is pure Python in the new `config_updates.py` module: walk each CONFIG_PROTECT
directory (minus MASK, from the settings facade) for `._cfg????_*`, excluding `.*~` and
`.*.bak`, mapping each pending file to its live path by stripping the prefix — the exact
semantics of `find_updated_config_files` and `chk_updated_cfg_files`, mirrored in ~30
lines.

*Evidence:* `find_updated_config_files` shells out to `find` internally, and its only
production caller is the private `_emerge`; the pattern `._cfg????_*` is fixed by
`new_protect_filename`, which writes it.

*Alternatives:* calling the util function through the facade (a subprocess inside the
typed layer, for logic this small); shelling out to `etc-update` (interactive menus).

### 3. Tool surface, naming, and session gates

Four tools in one registry module, `config_updates.py`, registered under the "Package
installation" domain (the module completes the merge lifecycle):

- `list_config_files_updates` — read-only, no session, paginated. Rows: live path, all
  pending versions, owner CPV from the vdb (unknown reported honestly), live-vs-vdb
  match flag, guidance. The name deliberately parallels the existing
  `list_packages_updates`; the descriptions separate them (planning vs post-merge state).
- `get_config_update_diff` — read-only, no session; live path plus optional pending
  selection (default latest); unified diff, added/removed/changed counts, similarity
  ratio; truncation only with an announcement, pointing at `read_file` modes.
- `get_config_update_draft` — scratch write, no session (extraction precedent); see
  decisions 5–6.
- `update_package_configuration` — the only session-gated tool (host mutation),
  journaled like file-tool mutations.

*Alternatives:* one tool with subcommand parameters (the project's surface is small
focused tools); a separate registry domain (none fits better — "Package installation"
owns the merge lifecycle).

### 4. Resolver actions: keep_existing / accept_new / merge

Direct mapping of the `etc-update` per-file menu (replace → `accept_new`, keep →
`keep_existing`, merge → `merge`), minus the interactive parts. `merge` takes an
optional `draft_path` and optional `notes`; without a draft it is the acknowledgment of
a manual file-tool merge — the LLM edits the live config with `edit_file` directly
(allowed: the built-in protection floor does not cover ordinary configs), then the
resolver deletes the pending files. The server cannot verify a manual merge; the spec
says so plainly, and the journal plus `notes` carry the audit.

*Evidence:* the operator rejected the full-content merge parameter — configs can be
huge while only a few lines change; file tools already edit the live path. `merge` with
a draft covers the format-overhaul case (decision 5).

*Alternatives:* full-content parameter (rejected by the operator); a patch parameter
(error-prone to compose by hand); forcing every merge through a draft (loses the
surgical `edit_file` path the operator asked for).

### 5. Two-way marker draft, pure Python

The draft merges the live file against the selected pending version with
`difflib.SequenceMatcher` opcodes: identical regions pass through byte-identical,
diverging regions become `<<<<<<< current` / `=======` / `>>>>>>> update` blocks. Not
three-way: the merge base (the old package default) is generally unrecoverable — the
vdb stores only CONTENTS md5s, and `/usr/share/doc/<old-pf>` is removed with the old
merge — and `etc-update`'s own human merge is effectively two-way for the same reason.

*Evidence:* project rule — unit tests stay independent of Gentoo and Portage; a GNU
`diff3` subprocess would make draft coverage integration-only and add a host dependency.

*Alternatives:* GNU `diff3` subprocess (better marker nesting on heavily interleaved
diffs, rejected for testability; the fallback if prompt tests show difflib output is
mush); no draft tool at all (rejected by the operator — the tool is implemented).

### 6. Draft placement, permissions, and lifecycle

Drafts land under the scratch root (extraction's `DEFAULT_SCRATCH_ROOT` pattern, own
subdirectory), mode `0600`, deterministic name per conflict — regeneration replaces the
prior draft and its in-progress edits, warned in the tool description. The protected
scratch root is refused (extraction's check); every draft response carries the cleanup
hint (scratch is under `/tmp`, cleared on reboot; no sweeper). Mode `0600` because a
draft of a secret-bearing config — `mcp-gentoo.toml` itself is CONFIG_PROTECT-protected
and carries the token — must not leak through world-readable scratch; `etc-update` keeps
its merge temp files in a secure tempdir for exactly this reason.

*Alternatives:* unique name per call (litter, ambiguous "latest"); world-readable draft
(secrets); a sweeper (extraction decided `/tmp`-is-temporary is enough).

### 7. Atomic installs preserve owner and mode; confmem is untouched

`accept_new` and `merge` install through the ADR 0009 I/O pattern — tempfile in the
target directory, fsync, read-back verification, atomic swap — then restore the live
file's owner and mode (the pending file's attributes are the package's defaults, not the
admin's). Pending files are deleted after a successful install. confmem is never
written: `vartree._protect` records the produced update's md5 at merge time, so a later
identical merge is suppressed by Portage itself, and `accept_new` makes live equal the
new default anyway.

*Alternatives:* composing `copy_path`/`rename_path` from file tools (target attribute
preservation is not guaranteed, and a multi-step host mutation is the anti-pattern the
sanctioned-writer series exists to prevent); touching confmem (Portage owns it; a
divergent writer risks suppressing real conflicts).

### 8. Protection wins, with the standard status

The resolver refuses any target covered by the protection model — built-in or operator
`[protected_paths]` — with the shared `protected_path` status, machine-readable rule,
and a reason naming the pattern: the exact shape `file_tools` and profile link
management already use. The draft flow stays available for such configs (the draft is a
scratch file; the operator's protection bounds mutations of the live path, and the
manual-merge acknowledgment is equally blocked — consistent: an operator-protected
config is resolved by hand, outside the server).

*Evidence:* package-removal's rule — "Where protection refuses a path, protection
wins"; the operator's decision recorded in exploration.

*Alternatives:* letting the resolver override protection (breaks the meaning of
operator patterns); a bespoke status (the shared vocabulary already exists).

### 9. Guidance carries the rule at every touchpoint

The values-vs-format rule and the documentation/news detour appear in: the snapshot
reason, the list guidance, the diff result, the draft result, and the tool descriptions
of the three read tools and the resolver's `merge`. The pointer is unconditional — the
statistics inform the caller's judgment of scale; the server does not decide what is
"format-level". The rule text is a single shared constant so the wording cannot drift
between touchpoints.

### 10. The `.blk` errata

`INSTALL.md` and ADR 0026 claim CONFIG_PROTECT yields `.blk` files on upgrade. No `.blk`
exists anywhere in the Portage tree, and the project's own stand captures show
`._cfg0000_*`. After stand re-verification (task 1), `INSTALL.md` is corrected and ADR
0026 carries a one-line errata note — a factual correction, its decisions unchanged.

### 11. The write-boundary ADR

ADR 0027 (next number at writing time), fifth in the series: the sanctioned-writer
scope (conflict paths only — a path without pending files is refused), atomic I/O per
ADR 0009, owner/mode preservation, protection-wins, no subprocess, confmem untouched,
and the rejected alternatives (etc-update/dispatch-conf shelling for their
human-oriented output — ADR 0015's reasoning verbatim; full-content parameter; diff3
subprocess). The boundary audit test sanctions `config_updates.py` as the only writer of
conflict resolutions, mirroring the `make.conf` audit's shape.

## Risks / Trade-offs

- **difflib marker quality on heavily interleaved divergence** → blocks degrade to
  larger honest regions, never to wrong content; prompt tests on the stand expose
  mush; the documented fallback is a `diff3` subprocess (decision 5).
- **`live_modified` semantics** — verified on the stand (trap 59): after a
  conflict merge the vdb CONTENTS records the *new default's* md5, so the
  flag means "the live file is out of sync with the package's record"
  (i.e. unresolved), not "the admin modified it" — the docs say exactly
  that, and the diff remains the primary signal.
- **Symlinked live configs are refused in v1** → honest `unsupported_file_type`;
  etc-update's REPLACE-style handling is a documented future change, not a gap the
  caller cannot see.
- **Manual-merge acknowledgment is unverifiable** → the spec states the limitation; the
  journal plus `notes` carry the audit trail.
- **Secret-bearing configs pass through `/tmp` as drafts** → mode 0600, cleanup hint,
  reboot clearing (extraction precedent); the exposure window is documented.
- **The completion scan adds latency to every completed run** → the scan is bounded
  (CONFIG_PROTECT roots, glob only, no content reads); failure degrades to
  `unavailable` and never fails the run.
- **Conflicts older than the daemon surface in the first completed run's snapshot** →
  a feature of state-based scanning, documented; `list_config_files_updates` is the
  on-demand path regardless.

## Migration Plan

Additive change: four new tools, one new status block, no host-state migration, no
existing contract altered (the news-snapshot requirement is untouched). Rollback is a
release revert; pending `._cfg` files on a host are inert data either way. The docs
errata (decision 10) land in the same change after stand verification.