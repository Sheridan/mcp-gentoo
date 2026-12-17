# Emerge output fixtures — provenance

Real captured emerge output from the QEMU test stand (Portage 3.0.83,
`default/linux/amd64/23.0/desktop/systemd` profile, minimal world,
`EMERGE_DEFAULT_OPTS="--getbinpkg"`), captured 2026-12-14/15 while
verifying the installation run model (openspec change
`add-package-installation`, research tasks 1.1–1.3). The failure scenarios
ran against a throwaway overlay (`mcgtest`) built inside the VM; the
stand's overlay is gone with the VM overlay, but these captures are the
evidence the marker parsers in `src/mcp_gentoo/install_runner.py` encode.
The verified formats are documented as traps 48–56 in
`docs/portage-api-traps.md`. The `u`-series captures were taken 2026-12-15
while verifying the removal run model (openspec change `add-package-removal`,
task 1.2) against the curated package `app-text/html2text`; the lock
contention capture used a holder built on Portage's own mechanism
(`fcntl.lockf` — a `flock(1)` holder does not contend, the lock namespaces
are separate on Linux).

Fixture map (each failure line appears twice in the captures — colored in
the live stream, plain in the end-of-run summary; trap 50):

| File | Scenario |
|---|---|
| `00-fail-pretend.log` | overlay ebuild without a Manifest → `masked by: corruption` (trap 49) |
| `01-fail-real.log` | compile-phase failure: `* ERROR: … failed (compile phase)`, crash summary lines (trap 52–53) |
| `02-mask.log`, `r2-mask.log` | `package.mask` → `masked by: package.mask` |
| `03-keyword.log`, `r2-keyword.log` | `KEYWORDS="-*"` → `masked by: missing keyword` |
| `04-blocker.log`, `r2-blocker.log` | `[blocks B]` hard blocker against an installed package |
| `05-fetch.log`, `r3-fetch.log` | unpack failure of a corrupt distfile (`gtar` error, `failed (unpack phase)`) |
| `06-sandbox.log`, `r2-sandbox.log` | install-phase failure without `${S}` (superseded by `r4-sandbox.log`) |
| `07-digest.log`, `r2-digest.log`, `r4-digest.log` | Manifest variants → corruption mask (trap 49) |
| `r4-fetch.log` | true fetch failure: mirror 404s, `Couldn't download … Aborting.`, `Failed to emerge` |
| `r4-sandbox.log` | sandbox violation: `ACCESS DENIED: open_wr_creat` |
| `r5-digest.log` | digest mismatch: `Refetching... File renamed to …_checksum_failure_…` |
| `r5-kg.log` | `--keep-going=n` overrides `EMERGE_DEFAULT_OPTS`' implied `-k`: run stopped at the first failing package (trap 54) |
| `r6-conf1.log`, `r6-conf2.log`, `r7-conf1.log`, `r7-conf2.log` | config-protect outside a TTY: auto `._cfg0000_*`, no prompt, `needs updating` notice (trap 51); `r7-conf1.log` also proves the FILESDIR `doins` mechanism |
| `r8-bg.log`, `r8-fg.log` | two concurrent emerges in their build phases: no lock contention observed (the lock rides the merge phase) |
| `a1-remerge-default.log` | `[ebuild R ]` remerge of an installed atom by default; `--noreplace` plans nothing (trap 48) |
| `a3-success-markers.log` | the success-marker sequence: `Emerging (N of M)`, phase lines, `Installing (N of M)`, `Recording … in "world"`, `Completed (N of M)`, and emerge's own news notice (trap 55) |
| `a4-ask.log` | `--ask` outside a TTY: `"--ask" should only be used in a terminal. Exiting.` (trap 51) |
| `timing-vm-world.log` | `--pretend --deep --update @world` on the stand's minimal world: 5.7 s resolution (trap 56) |
| `verbose-world-update-console.log` | The operator's console `emerge @world -pvuDN` on the host: `[binary …]` binhost entries (`N g`, `gU`), soft `[blocks b]` lines, the USE change markers (`LLVM_SLOT="23%* -20 -21 -22*"`), per-entry sizes, the `~` mask column — the capture that exposed the original single-character parser's gap (trap 57) |
| `host-world-update-verbose.log` | A full host run of `emerge --update --deep --changed-use --pretend --verbose @world`: 33 entries, the `Total: …, Size of downloads:` summary with a U+202F-grouped size, `!!!` world-problem notes whose atom list continues on the next bare line, news notices, multi-slot old versions (trap 57) |
| `u1-unmerge-success.log` | a real `emerge --unmerge` of one package: the warning banner, the `selected:`/`protected:`/`omitted:` plan block, `All selected packages: …`, the built-in 5-second safety countdown (`>>> Unmerging in: 5 4 3 2 1`, `_emerge/countdown.py`), and the per-package `>>> Unmerging (1 of 1) <cpv>...` marker — with **no completion marker**: the exit code is the outcome |
| `u2-lock-contention.log` | lock contention captured with an `fcntl.lockf` holder: `* waiting for lock on /var/db/.pkg.portage_lockfile ... [ ok ]` — emerge waits, then proceeds and exits 0; the wait is informational, the `lock` class is for a run that fails on the lock |
| `u3-no-match.log` | an unmerge atom matching nothing installed: exit 1, `--- Couldn't find '<atom>' to unmerge.` and `>>> No packages selected for removal by unmerge` |
| `c0`–`c4` logs, `c1`–`c4` layouts, `c5-vdb-md5.txt`, `c6-blk.txt`, `c7-final-state.txt` | config-conflict research for `add-config-file-updates` (captured 2026-12-16 on the stand against a rebuilt throwaway `mcgtest` overlay, Portage 3.0.83): the basic conflict and its aggregated notice (trap 58), the confmem remerge rejection (trap 59), multi-version `._cfgNNNN_` numbering and symlink forcing (trap 60), the vdb CONTENTS md5 semantics (trap 59), the absent `.blk` files (trap 60), and the final `/etc` state after three upgrades |
| `facts-63-selective-implications.log` | `unify-install-tools` fact battery (captured 2026-12-17 on the stand, Portage 3.0.83): a plain `--pretend` of an installed atom plans its remerge — as a binhost binary `Rg` revision there, the local tree offering no `-1` — while `--changed-use` plans nothing: `--selective` is implied (trap 63) |
| `facts-64-noreplace-does-not-cancel-drift.log` | USE drift forced through a throwaway `PORTAGE_CONFIGROOT=/tmp/cr` copy with one `package.use` entry (`app-arch/gzip static`) — the vdb untouched, `--pretend` only: `--changed-use` and `--noreplace --changed-use` both plan `[ebuild R]` with the `static*` marker (trap 64) |
| `facts-66-deep-noop-install-path.log` | `--noreplace` and `--noreplace --deep` plan identically (nothing): `--deep` is a no-op on the install path (trap 66) |
| `facts-67-newuse-subsumption.log` | under the same drift, `--newuse` and `--newuse --changed-use` plan identical merge sets: subsumption (trap 67) |
| `d1-depclean-pretend.log` | `emerge --depclean --pretend` (exit 0), the planner's real shape: the classic removal block (`selected:`/`protected:`/`omitted:`, `All selected packages: =cat/pkg-ver`) plus the depclean summary lines — **no merge-list entries at either verbosity** (trap 69); one candidate (`app-editors/nano`) on the fresh stand |
| `d2-depclean-empty.log` | the empty case after the single candidate's real unmerge: `>>> No packages selected for removal by depclean` + `>>> To see reverse dependencies, use --verbose` + `Number to remove:     0` (trap 69) |
| `d3-depclean-unresolved-deps.log` | abort class (b): after the sync, the installed `efibootmgr-18-r2` requires `sys-apps/pciutils` (not installed) → `Dependencies could not be completely resolved`, exit 1, before any removal list (trap 71) |
| `d4-depclean-set-abort.log` | abort class (a): `/var/lib/portage/world_sets` referencing `@definitely-not-a-set-xyz` → `!!! Aborting due to set configuration errors`, exit 1 (trap 71) |
| `d5-depclean-bdeps-y.log` | `--with-bdeps=y`: removal block and summary byte-identical to `d1` — build dependencies are accounted by default on 3.0.83 (trap 72) |
| `d6-depclean-ask-injection.log` | `EMERGE_DEFAULT_OPTS="--ask"` (tail capture): ignored by the pretend run, exit 0, full list (trap 72) |
| `d7-depclean-jobs-injection.log` | `EMERGE_DEFAULT_OPTS="--jobs=8"` (tail capture): no effect on the pretend run, exit 0 (trap 72) |
| `d8-depclean-provided-world.log` | the candidate in both the real world and `package.provided`: **not** selected (`Number to remove:     0`, world count raised) — world membership beats provided, contra the preamble's claim (trap 73) |
| `d9-unmerge-candidate.log` | a real `emerge --unmerge` of the depclean candidate (`app-editors/nano`): the u1 block format plus the `!!!` system-profile warning, the 5-second countdown, and the `(1 of 1)` marker; ANSI codes survive `--color=n` in the elog section (trap 50 reconfirmed) |
| `d10-unmerge-batch-25.log` | unmerge at scale (task 1.6): 25 `=cat/pkg-ver` atoms in one run, exit 0, `>>> Unmerging (i of 25)` numbered 1..25 — the per-package regex scales. Also the atom-form facts: a `=cat/pkg` atom without a version → `!!! '=cat/pkg' is not a valid package atom.`, exit 1; an empty atom list → `emerge unmerge can only be used with specific package names`, exit 1 (trap 74) |
| `d11-depclean-pretend-verbose.log` | the same pretend with `--verbose`: 5182 lines — a `pulled in by:` keep-reason dump for all 751 installed packages between resolution and the removal order; the removal block and summary are identical to `d1`, and neither verbosity prints a slot, a repository, or a size for the candidates (trap 70) |

The `d`-series was captured 2026-12-17 on the fresh golden stand
(Portage 3.0.83) while verifying the depclean planner and executor
(openspec change `add-package-depclean`, tasks 1.1–1.6), with a clean
`EMERGE_DEFAULT_OPTS` except the two injection tests. Two stand facts
matter for reading them: the world portage actually reads is
`/var/lib/portage/world` (the commented `/etc/portage/world` copy is
ignored — a stand quirk worth its own look, flagged out of scope), and
`qlist -I` prints bare `cat/pkg` names, not cpvs — the vdb directories
`/var/db/pkg/*/*` are the cpv source when building atom lists (trap 74).

The unit suite's marker fixtures are inline strings derived from these
captures; these raw logs stay here as the provenance the parsers were
written against.