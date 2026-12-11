# 0010. Repository management: write boundary and sync guard

The `repositories` capability is the project's second write capability and the
first to span both write boundaries recorded so far. This ADR records where each
operation lands, the async sync machinery, and the cross-cutting read guard —
decisions that sit across the typed facade ([ADR 0003](0003-typed-portage-facade.md)),
the sets write boundary ([ADR 0009](0009-sets-write-boundary.md)), and the
`emerge` subprocess.

**add/remove edit `repos.conf` directly; sync runs `emerge`.** Adding and
removing a repository is configuration data — `/etc/portage/repos.conf` — so it
follows the ADR 0009 precedent: direct, atomic file edits, never the `emerge`
subprocess, which has no command to add or remove a repository section at all.
An add writes a `[name]` section into a server-owned subfile
(`mcp-gentoo.conf`) so the server never edits a file the administrator owns; a
remove excises one section by line surgery across the repos.conf files — a
section may live in any of them, including one `eselect` added — preserving every
other section, comment, and blank line byte-for-byte. Both write through
tempfile + `os.replace`, the atomic path Portage's own set writer uses. Sync, by
contrast, is merge orchestration, so it runs `emerge --sync` as a subprocess per
ADR 0003. One capability spanning both, plus the machinery below, is
load-bearing enough for its own ADR rather than a silent mixing of boundaries.

**eselect is not used.** `eselect repository` wraps only these primitives
(fetch a catalog, edit repos.conf, `rm -r` a tree) and performs no sync itself.
Depending on it would add a third boundary the project has not sanctioned, and
its catalog fetch uses `wget` with no timeout — it hung for minutes on the target
host during exploration while `curl` fetched the same file in under a second. So
the catalog is fetched directly under a hard timeout (no cache), repos.conf is
edited directly, and sync goes through `emerge`.

**Sync is asynchronous, serialized by an in-memory tracker plus a PID file.**
`emerge --sync` takes no exclusive lock (Portage's `AsynchronousLock` is
build/merge only), so the daemon serializes syncs itself. The in-memory tracker
is the source of truth for the running daemon: it serializes concurrent
`sync_repository` calls and feeds `sync_status`, giving pull-style progress the
client polls while doing other work. A PID file with an `os.kill(pid, 0)`
liveness check survives a daemon restart, so an `emerge` orphaned by a crash is
detected rather than overlapped by a second sync. A bare lock file was rejected:
`flock` is released when the daemon dies while the orphaned child keeps running,
so a restarted daemon would not see it. A manual admin `emerge --sync` cannot be
serialized (the daemon does not hold its lock) — a documented limitation. Syncs
are never aborted: killing rsync or git mid-flight is riskier than letting an
idempotent sync finish.

**One predicate guards tree reads during a sync.** While a sync runs, the tree is
being modified, so a tool that reads it would report an inconsistent view. A
single predicate (`sync_state.is_syncing`) gates the tree-reading tools —
package inspection, search, dependencies, the USE-flag tools, and the
tree-resolving set membership — which refuse with `sync_in_progress`. The
convention is defined once in `query-conventions` rather than restated per tool.
Configuration- and network-only tools (the environment report, the repository
listing, the available catalog, `list_sets`, `sync_status`) are unaffected.

**A third sanctioned read adapter.** Repository configuration reads
(`settings.repositories`) go through `portage_repositories.py` rather than
bloating `portage_read.py`, which stays focused on package and flag reads; the
boundary audit sanctions it, mirroring how ADR 0009 sanctioned `portage_sets.py`.
The repos.conf INI editing, the catalog fetch, and the sync subprocess import no
Portage, so they need no sanction.

**Removal is guarded.** `remove_repository` refuses the main repository (every
overlay inherits from it), any repository another installed repository names as a
`master` (deleting it would leave them pointing at a missing master, which makes
Portage print an ERROR on every config load), and any repository a synchronization
is writing. Packages installed from a removed repository are not uninstalled —
they become orphaned and are left to other tools.

Rejected alternatives: editing repos.conf through `eselect` (unsanctioned
boundary, unbounded network fetch); a `configparser` round-trip for repos.conf
(it drops comments, the exact reason ADR 0009 rejected `EditablePackageSet.write`);
a bare `flock` for sync serialization (released on daemon death, orphans invisible);
a blocking sync with pushed progress notifications (unreliable for LLM clients to
observe, and it cannot do other work mid-sync); a per-tool status enum for the
guard (duplication across five capabilities for one behavior).