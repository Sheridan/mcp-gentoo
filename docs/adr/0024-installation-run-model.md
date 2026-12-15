# 0024. The installation run model

The server can now merge packages, and merging is the one operation the
service performs that no typed Portage API should ever carry: it rewrites the
system. This ADR records the execution model the installation capability
(`add-package-installation`) commits to — the decisions that shape every
module around it.

What this commits to:

- **Merges run as `emerge` subprocesses; the server never merges in-process.**
  [ADR 0003](0003-typed-portage-facade.md)'s API-vs-subprocess split puts
  system mutation on the subprocess side, exactly like the `emerge --sync`
  runner of `add-repositories`. The in-process Portage API stays read-only.
- **One run slot, shared by every kind.** Install, update, and pretend runs
  compete for a single slot; a start while it is occupied refuses with
  `install_in_progress`. The Portage lock serializes merges anyway, so a job
  queue would promise concurrency the host cannot deliver. The child's pid
  goes to a PID file (`/run/mcp-gentoo/install.pid`, env-overridable for
  tests), and a restarted daemon detects a live orphan via `os.kill(pid, 0)`
  and reports `orphaned` rather than starting a second run onto the same
  tree — the `sync_state` pattern, applied to merges.
- **Fail-fast is an enforced invariant.** The runner always passes
  `--keep-going=n` explicitly: the run dies at the first problem, the status
  names the failed package, and the fix-restart loop is driven by the LLM
  client. An explicit command-line flag beats `EMERGE_DEFAULT_OPTS`' implied
  `-k` (verified on the stand, trap 54), so the invariant holds regardless of
  host defaults. The operator rejected `keep_going` as a parameter.
- **The host's parallelism policy is judged, not overridden.** Before
  spawning, the runner's pre-launch gate inspects `EMERGE_DEFAULT_OPTS` and
  refuses emerge-level parallelism (`--jobs=N>1` or a bare `--jobs`/`-j`,
  which means unbounded) with `parallel_jobs_unsupported`, recommending the
  operator remove it. The runner never passes `--ignore-default-opts` (the
  host's policy stands) and never passes `--jobs=1` (silently overriding host
  policy is what the refusal exists to prevent). `MAKEOPTS` — compile
  parallelism inside one package — is not emerge-level parallelism and is not
  checked. Single-job execution keeps current-package tracking and failure
  attribution sound.
- **Flags are typed booleans, never raw emerge argv.** `add_to_world`,
  `noreplace`, `pretend` (install); `deep`, `changed_use`, `with_bdeps`,
  `emptytree`, `pretend` (update). Schema validation, safe journal payloads,
  and no escape hatches (`--root`, `--config`, `--nodeps`). `false` means
  "flag absent — host defaults apply", `true` means "flag passed". Operator-
  gated capabilities (`cancel_install`, `emptytree`) are documented as
  operator-only in the tool contract and reinforced in the prompts: the
  authorization spec forbids partitioning the API by scope, so the gate is
  textual, and that is recorded as a known limitation rather than invented
  away.
- **The journal record is finalized runner-side.** The start call journals a
  deferred record (`finished: false`); the runner finalizes it in place,
  exactly once, at the terminal outcome — completed, failed, or cancelled —
  even when the initiating session has closed. This evolves design decision 7
  of [ADR 0021](0021-session-audit-journal.md) (the sync finalizes on the
  first status observation): an unpolled run must still land its outcome in
  the journal, and `finished: false` must mean exactly one thing — the
  outcome is unknown because the daemon died. A side effect: `install_status`
  stays strictly read-only, unlike `sync_status`.
- **`--noreplace` by default.** Verified against Portage 3.0.83 (trap 48):
  explicit atoms remerge even when installed, without it. The default makes
  the fail-fast restart loop cheap — merged atoms stay merged, the failed atom
  rebuilds — and `noreplace: false` restores remerge semantics for callers
  that want them.

Rejected alternatives:

- **In-process merges through the Portage API** — unsanctioned by ADR 0003,
  unsafe for host mutation, and it would put the daemon's lifetime inside the
  merge's.
- **A multi-job queue with per-job ids (`search_files` style)** — no real
  concurrency exists to model (the Portage lock), and the slot is the honest
  contract; revisit only if pretend planning ever runs beside merges.
- **Silently passing `--jobs=1`** — it would make the host's deliberate
  parallelism invisible to the operator; the refusal plus prompt guidance
  surfaces the conflict instead.
- **Raw emerge flag passthrough (even whitelisted)** — parsing and quoting
  risk, worse journal readability, and a widening escape hatch; the typed
  flags cover every operation the loop needs.
- **Poll-side journal finalization (the sync precedent)** — a run nobody
  polls again would leave a successful outcome unrecorded; runner-side
  finalization makes the journal independent of client behavior.