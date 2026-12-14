# 0022. The data directory: persistent state under automatic protection

The session journal (ADR 0021) is evidence — an audit trail is only worth
having if it can be trusted. Left alone, the file tools could rewrite or
erase history: `edit_file` over a `tools_called.json`, `delete_path` over a
session directory, and the trail stops being evidence. So the daemon's
persistent state lives under one configurable root — `[paths] data`,
default `/var/lib/mcp-gentoo`, the journal at `<data>/history` — and that
root joins the filesystem protection model automatically.

What this commits to:

- **One root, created by the daemon.** The data directory and the journal
  root are created at startup, root-only (mode `0700`): journal records
  carry file content — an `edit_file` record carries the edit — so the
  directory is secrets-class state, the exposure class the debug log tier
  already carries (`docs/logging.md`), and the deployment docs state it
  beside that warning.
- **Automatic protection, one rule.** The configured data directory joins
  the effective protected set as the `data_directory` rule of
  `path_protection`: file-tool mutations targeting it or anything beneath
  refuse `protected_path` — the descendant walk covers it too, so a
  recursive delete of an enclosing directory refuses whole. Reads, listing,
  and search stay open: protection covers mutations, never reads. The rule
  is unconditional — configuration adds protections, it never removes this
  one — and it follows the configured value, resolved with the
  `MCP_GENTOO_DATA_DIR` override applied. The own-config rule is the
  precedent for a dynamic, runtime-derived protection.
- **The journal writes itself, not through the file tools.** The
  session-history tools and the mutation recorder write the journal
  directly; they are not file mutation tools, so the rule does not reach
  them — `add_session_comment` appends under the rule without refusal.
- **The override is the test seam.** `MCP_GENTOO_DATA_DIR` wins over the
  configured value, mirroring `MCP_GENTOO_SYNC_PID_FILE`: the integration
  and QEMU harnesses point every server at a per-start scratch directory,
  and no test run writes under `/var/lib/mcp-gentoo`.

Rejected alternatives:

- **Protection through `[protected_paths]` configuration only** — an
  administrator who forgets the pattern gets a silently writable journal;
  for the trail to mean anything the protection cannot be optional.
- **No protection at all** — the journal would be advisory data any tool
  could rewrite; rejected with the capability's premise.
- **A history-specific key (`[history]`)** — narrower than the intent: the
  stated design is the daemon's data directory with history as its first
  consumer, and a general `[paths] data` saves every future consumer from
  inventing its own key.
- **Folding the data directory into the built-in minimum patterns** — the
  minimum is hard-coded, but the protection must follow the configured
  value; a separate dynamic rule does that without pretending the path is
  a constant.