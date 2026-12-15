# Design

## Context

See proposal.md — Why. The constraints that shape this design:

- **Existing patterns.** `repo_sync` + `sync_state` already run a background
  `emerge` subprocess with a PID file, orphan detection on daemon restart,
  and a pollable status. `search_files` established the job model with a
  status tool. `scan_runner` established off-loop blocking work with a
  replaceable seam. The session journal (`session_journal`) has the deferred
  record mechanism (`record_call(finished=False)` + `finalize_record`) used
  by `sync_repository` today.
- **ADR 0003** splits Portage access: reads go through the typed facade,
  system mutations go through subprocesses. Merging is a mutation.
- **ADR 0023** (portage-compat gate) bounds which Portage API surface the
  server may use; new reads (settings, ebuild metadata) go through the
  existing sanctioned modules or extend the gate deliberately.
- **Authorization** forbids partitioning the API by scope: one credential
  reaches everything. "Operator-only" therefore lives in contract text and
  prompts, not in code.
- **Host facts verified during exploration** (man emerge, portage 3.x; host
  notes user-verified): explicit atoms remerge when already installed unless
  `--noreplace`; dependencies do not remerge; `--update` implies
  `--selective`; emerge stops at the first failure by default; a bare `--jobs`
  means unbounded parallelism; `PORTAGE_TMPDIR` is non-default on this host;
  build directories are `0700 portage:portage`; the daemon runs as root.
  Items not yet verified live (non-TTY behavior, marker formats, pretend
  timing) are research tasks, not assumptions.

## Goals / Non-Goals

**Goals:**

- A complete fail-fast merge loop: start → status → diagnose → fix with
  existing layer-B tools → restart, exiting only on success or operator
  cancellation.
- Honest status states, including degradation (`unknown`) instead of lies.
- Durable audit: every real start journaled, every conclusion finalized by
  the runner, orphans detected across daemon restarts.

**Non-Goals (design level):** removal/depclean, etc-update and `._cfg`
conflict scanning (future change — the completed-result shape must leave
room for it), a `reinstall` flag, `emerge --resume`, automatic run timeouts,
binhost policy, multiple concurrent runs.

## Decisions

1. **Merges run as `emerge` subprocesses; the server never merges
   in-process.** ADR 0003's API-vs-subprocess split: system mutation belongs
   to the subprocess side, matching `repo_sync`. Alternative considered:
   driving the Portage merge API in-process — rejected, unsanctioned and
   unsafe for host mutation.

2. **One run slot for all kinds (install, update, pretend), tracked in
   memory with a PID file beside it.** The Portage lock serializes merges
   anyway, so a queue would promise concurrency the host cannot deliver;
   the slot is the honest contract. The PID file follows `sync_state`: a
   restarted daemon detects a live orphan via `os.kill(pid, 0)` and reports
   `orphaned` instead of starting a second run onto the same tree.
   Alternative: `search_files`-style multi-job ids — rejected for v1 (no
   real concurrency to model; more contract surface).

3. **Fail-fast is an enforced invariant: the runner always passes
   `--keep-going=n` explicitly.** `EMERGE_DEFAULT_OPTS` could contain
   `--keep-going`; the explicit flag keeps the invariant regardless of host
   defaults. The operator rejected exposing `keep_going` as a parameter.
   Alternative: rely on emerge's default — rejected, the host can weaken it.

4. **Pre-launch check of `EMERGE_DEFAULT_OPTS` for emerge-level
   parallelism; refuse with `parallel_jobs_unsupported`.** `--jobs=N>1` or a
   bare `--jobs`/`-j` (unbounded) refuse the start; the reason recommends
   removing the option or setting `--jobs=1`, and prompts direct the LLM to
   ask the operator. Pretend is exempt (nothing merges). The runner never
   passes `--ignore-default-opts` (host policy respected) and never passes
   `--jobs=1` (that would silently override host policy — the refusal exists
   precisely so the operator decides). `MAKEOPTS` is package-internal
   compile parallelism and is not checked. The check token-scans the option
   value through the existing make.conf facade; quoting edge cases are
   documented, not solved. Rationale for the gate: single-job execution keeps
   `current_package` tracking and failure attribution sound. Alternative:
   pass `--jobs=1` unconditionally — rejected by the operator.

5. **`--noreplace` is passed by default, exposed as `noreplace` (default
   true).** Evidence: the portage 3.x man page — command-line atoms remerge
   even when installed, without it; dependencies never remerge by default.
   This makes the restart loop cheap and idempotent: atoms that merged stay
   merged, the failed atom rebuilds. The Ansible `portage` module defaults
   the same way. Alternative: always pass it — rejected, it would remove
   legitimate remerge semantics (the future `reinstall` flag would exist
   anyway); never pass it — rejected, every loop iteration rebuilds merged
   atoms (hours per pass). Trade-off: rebuilding an *installed* package after
   a config fix is not reachable with defaults — the caller passes
   `noreplace: false`.

6. **Journal: deferred record at start, runner-side finalization at
   conclusion.** The start call journals `finished: false` with its immediate
   result; the runner finalizes the record itself when the run concludes —
   completed, failed, or cancelled — exactly once (the `finished` flag is the
   dedup guard), targeting the initiating session even when closed, never
   reactivating it. This evolves design decision 7 of `add-session-history`
   (sync finalizes on the first status observation): with runner-side
   finalization the terminal result reaches the journal even if nobody polls
   again, and `finished: false` means exactly one thing — outcome unknown
   (daemon died). A side effect: `install_status` stays strictly read-only,
   unlike `sync_status`. Alternative: poll-side finalization (sync
   precedent) — rejected; an unpolled run would leave a successful outcome
   unrecorded.

7. **Typed boolean parameters, never raw emerge argv.** Flags:
   `add_to_world`, `noreplace`, `pretend` (install); `deep`, `changed_use`,
   `with_bdeps`, `emptytree`, `pretend` (update). Schema validation, safe
   journal payloads, and no escape hatches (`--root`, `--config`,
   `--nodeps`). Semantics: `false` = flag absent (host defaults apply),
   `true` = flag passed. Alternative: whitelisted raw strings — rejected,
   parsing and quoting risk with no gain.

8. **No output tails in status; failure information is class + package +
   marker reason.** Diagnosis flows through `package_install_work_files` and
   the filesystem tools (`read_file` head/tail on `temp/build.log`). Rationale:
   bounded LLM context; the diagnostics path already exists. Operator
   decision. Alternative: capped tail in the failed status — rejected.

9. **Problem classification extracts emerge's own markers; the enum is
   stable; `unknown` is the honest fallback.** Markers (from emerge's output,
   to be verified on portage 3.x in the QEMU research task): `* ERROR: <cpv>
   failed (<phase> phase)`, `!!! <atom> blocked by <pkg>`, "no ebuilds to
   satisfy", masking messages, digest failures, fetch failures. The server
   structures, it does not invent a classification. Resolution-phase
   failures (mask, blocker, license, use-change, slot-conflict) have no build
   directory — the reason field carries the extracted marker as the only
   source. Alternative: in-house depgraph analysis through the API —
   rejected for v1 (fragile, large gate surface).

10. **Incremental line-based stdout capture; `LC_ALL=C`; controlled
    environment.** The runner reads the pipe line by line so a full pipe
    buffer can never stall emerge; marker parsing must not depend on locale;
    the spawn goes through a replaceable `_spawn` seam so unit tests need no
    Portage or emerge (the `repo_sync` pattern). Phase state for `running`
    comes from emerge's phase lines; the work-directory markers
    (`.prepared`, `.unpacked`, `.configured`) are the diagnostics capability's
    progress source, not the status's.

11. **`cancel_install` kills the process group** (emerge plus its compiler
    children): SIGTERM, a grace period, then SIGKILL. Cancellation during a
    merge is best effort — a killed qmerge leaves traces the restart loop
    repairs. The cancel-vs-completion race is settled by the journal's
    finalize-once guard and the run-state transition: the first terminal
    transition wins, the status reports whichever it is. No parameters — the
    slot is single.

12. **The completed result carries a post-merge news snapshot**, taken
    through the `portage_news` facade behind a replaceable count seam (the
    `repo_sync` `_count_news` pattern): upgrades often carry GLEP 42
    post-upgrade instructions, and the status must point at `list_news` /
    `read_news`.

13. **Operator gates are contract text plus prompts.** `cancel_install` and
    the `emptytree` parameter are documented as "only upon an explicit
    operator command" (`emptytree` additionally: run pretend first). The
    authorization spec forbids scope partitioning, so this is the only
    mechanism; `tests/prompts/` reinforces it and
    `tests/unit/test_prompt_coverage.py` verifies coverage.

14. **Pretend runs occupy the single slot** (operator decision). Uniform
    contract ("one active operation"), and a large-set resolution is CPU
    work that should not overlap a merge anyway.

15. **Unit tests stay independent of Gentoo and Portage** (project rule):
    spawn seam, PID-file env override, journal seams, marker fixtures. Real
    Portage coverage lives in `tests/integration` and the QEMU stand, where
    the research tasks also run.

16. **The merge-list grammar is source-verified, not guessed** (revision
    after the first live use exposed `[binary …]` and multi-symbol lines
    the original single-character `[ebuild X]` parser dropped). The
    renderer lives in `_emerge/resolver/output.py` and
    `resolver/output_helpers.py` of the installed portage (3.0.83, read on
    the host): entry prefixes are `pkg.type_name` (`ebuild`, `binary`), the
    `blocks` annotation (symbols `b`/`B`), and for non-merge entries the
    `operation` padded to 13 (`nomerge`, `uninstall` — unreachable from our
    merge-only, ordered runs, but the parser surfaces any unknown prefix as
    a raw entry instead of dropping a line). The symbol field is a fixed
    seven-position string (`PkgAttrDisplay.__str__`): interactive `I`,
    new/reinstall `N`/`r`, new-slot/replace `S`/`R`, fetch-restriction
    `F`/`f`/binhost `g`, update `U`, downgrade `D`, and the mask character
    `#`/`*`/`~` (shown at verbosity > 1). Verbosity maps `--verbose`→3,
    unset→2, `--quiet`→1 (`_DisplayConfig`), and slot, repository, and
    per-package size print only at 3 (`output.py` verbosity gates) — which
    is why the first live report lost them. The `Total: N packages (…),
    Size of downloads: …` summary and the `Dependency resolution took …`
    line are parsed for the official counts and download size rather than
    recomputed.

17. **Pretend runs always pass `--verbose`; real runs never do.** Verbosity
    3 is the only level that guarantees the full grammar (slots,
    repositories, mask column, sizes, USE strings with `*`/`%` change
    markers) for every entry, and the planning report exists to carry them.
    Real runs keep their output quiet: the diagnosis path reads the build
    logs, not the stream. Verbose is a runner invariant, not a caller
    parameter — one more knob for the LLM to get wrong buys nothing here.

18. **`list_packages_updates` is a dedicated asynchronous entry point to
    the same planning mechanism.** It starts a pretend update run through
    the runner and the single slot (design decision 14's uniformity — and
    a plan queried while a merge is active would read a vdb in flux, so the
    refusal is the honest answer); no session, no journal record, jobs gate
    exempt (nothing merges); `read_only_hint=True`. The enriched plan,
    blocks, totals, and issues arrive through `install_status` like every
    other run. `install_updates(pretend=True)` stays for the loop: one
    mechanism, two names, and the query tool's description carries the
    "collect everything about an update, including the problems visible in
    a pretend" contract the operator asked for. The query's typed flags
    default to the canonical update scope (`deep` and `changed_use` true —
    the operator's `-pvuDN` mental model; the first live comparison against
    the host console exposed the narrow-default gap), while the action
    tool's stay false: a query answers "what would the normal update do",
    and a pretend of an action run mirrors that action's own flags.
    Alternatives considered: a
    synchronous one-shot tool (rejected — resolution measured at 109 s cold
    on the operator's own host; a blocking query that long is a timeout
    trap) and a separate job lane with its own status (rejected — a second
    state channel to keep honest for one field).

19. **The enriched plan keeps raw fields first; derivations are advisory.**
    Entries carry the verbatim symbol string and the parsed positions; the
    `issues` list (downgrades `D`, fetch-restricted `F`, interactive `I`,
    unresolved blocks `B`, unstable keyword `~`, forced reinstall `r`) is
    derived from the positions and blocks, and the `blocks` list carries
    emerge's own annotation text verbatim. When the grammar drifts, the raw
    fields still tell the truth and the derivations simply go quiet.

**ADR:** decisions 2–5 and 7 form one load-bearing architecture decision —
the installation run model (subprocess runner, single slot, fail-fast
invariant, host-policy gate, typed flags). Record it as
`docs/adr/0024-installation-run-model.md` (task below); decision 6 is an
evolution of ADR 0021's session journal and is noted there rather than
getting a new ADR.

## Risks / Trade-offs

- **Marker parsing is fragile across Portage versions** → the marker
  vocabulary is verified on Portage 3.0.83 and recorded in
  `docs/portage-api-traps.md` (traps 48–56) with the captured outputs kept
  as fixtures under `tests/integration/fixtures/emerge-output/`; every
  parser degrades to `unknown`/honest fallbacks; the failure enum lives in
  the spec so changes are visible.
- **`EMERGE_DEFAULT_OPTS` token-scan has quoting edge cases** → documented
  limitation; the check is a guard, not a parser of shell grammar; verified
  on the QEMU stand.
- **Daemon crash mid-run** → PID-file orphan detection; journal record stays
  `finished: false` (outcome unknown); the restart loop recovers because
  merged atoms are skipped.
- **Cancel during merge leaves partial state** → best effort by contract;
  restart is the repair path; documented in the tool description.
- **Large-set pretend/resolution takes minutes** → asynchronous by design;
  no timeout (operator cancel is the escape hatch); QEMU research measures
  `--pretend` on the 584-atom `@world`.
- **`--noreplace` hides wanted rebuilds of installed packages** →
  `noreplace: false` exists; the future `reinstall` flag is the proper home.
- **Root daemon reading `0700 portage:portage` directories** → deployment
  documentation task; unit tests mock the filesystem, real coverage in
  integration.
- **Emerge's output drifts from the verified formats** (a Portage upgrade
  changes a marker) → the non-TTY and fail-fast behaviors are verified on
  the QEMU stand (traps 49–55: `--ask` exits immediately instead of
  hanging, config-protect auto-`._cfg`s, `--keep-going=n` overrides
  `EMERGE_DEFAULT_OPTS`); a drifted marker degrades to class `unknown` with
  the captured text, never to a wrong verdict; the operator cancel remains
  the escape hatch for a hung build.

## Migration Plan

New tools only; no data migration and no host state changes at deploy.
Rollout: merge, restart the daemon, regenerate the README tools section,
exercise the lifecycle on the QEMU stand (research tasks included). Rollback:
revert the release; in-flight runs are killed by the process-group semantics
of a stopped daemon — journal records remain `finished: false`, which is the
documented "outcome unknown" signal.

## Open Questions

None that would change the specs, the approach, or the task breakdown; the
unverified host behaviors are research tasks with defined fallbacks.