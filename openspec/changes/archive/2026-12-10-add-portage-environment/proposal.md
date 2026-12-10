# Proposal

## Why

Clients have no way to ask the server host "how is Portage configured here?"
— MAKEOPTS, FEATURES, PORTAGE_CONFIGROOT and the rest of the effective
configuration are only visible through `emerge --info` on a console, unstructured,
or by reading the config files by hand and redoing the merge themselves. A
single-call, structured report of the host's effective Portage configuration —
including which file each value comes from — lets an LLM client answer
configuration questions and debug surprises ("why is FEATURES like this?")
without shell access.

This change introduces spec-level behavior (a new read-only tool with observable
requirements); it is not pure tooling, so specs are required.

## What Changes

- New MCP tool (capability `portage-environment`): reports the host's effective
  Portage configuration as one deterministic list sorted by variable name. Each
  entry carries the variable's raw effective value and every source that
  mentions it (make.conf, make.globals, profile, /etc/env.d, or "computed by
  portage").
- Scope rule — the reported set is the file-based configuration layers (make.conf,
  make.globals, profile defaults, profile USE, /etc/env.d) **plus** the variables
  Portage injects into its settings itself (PORTAGE_CONFIGROOT, ROOT, EPREFIX and
  the injected USE/FEATURES/ACCEPT_KEYWORDS contributions). Variables that exist
  only because the server process happens to export them (KITTY_PID,
  INVOCATION_ID, ...) are cut. Verified on the target host (Portage 3.0.83):
  239 merged keys → 175 in scope → 174 reported (PORTAGE_REPOSITORIES excluded).
- `PORTAGE_REPOSITORIES` is excluded from the list: a 227-line repos.conf blob
  that deserves its own structured tool later (recorded in TODO.md).
- Values are reported raw: no interpretation, no splitting, no truncation;
  empty values are reported as empty (4 such keys on the host), never omitted.
- No filters, no pagination, no progress signalling: the result is one bounded
  list from a single fast read (config construction only, no tree scan).
- New read function in the typed adapter `src/mcp_gentoo/portage_read.py`
  (Portage-access convention, ADR 0003): a fresh `portage.config` per call,
  built under the Portage lock exactly like every other read — no caching, so
  an edit to make.conf shows up on the next call.
- The tool is registered in `src/mcp_gentoo/server.py` behind the existing
  authorization gate. Read-only; no new deployment surface.

Environment constraints verified against the target host rather than assumed:

- `os.environ` carries essentially no Portage variables (5 incidental keys,
  all from /etc/env.d), and the systemd unit sets no EnvironmentFile — the
  report must come from `portage.config`'s layers, never from the process
  environment. The settings object is still built with `env=dict(os.environ)`
  like every other tool, so reported values are what Portage itself would use.
- The settings `env` layer is a hybrid: of its 127 keys on the host, 63 are
  injected by Portage and absent from `os.environ`. Excluding the layer
  wholesale would drop PORTAGE_CONFIGROOT/ROOT/EPREFIX — variables users ask
  about — so the cut is per key: a key present in `os.environ` and absent from
  every file layer is noise (60 keys on the host, including token-like values
  such as HL_INITIAL_WORKSPACE_TOKEN).
- Portage 3.0.83 reads exactly `etc/make.conf` (no make.conf.d), so the
  "make.conf" source label is accurate.
- Reading a possibly-absent key with `settings[var]` raises NameError inside
  Portage itself (a bug in its KeyError warning path; the deprecated `mygcfg`
  crashes the same way). The adapter must read via `.get()`/`keys()` only;
  recorded in `docs/portage-api-traps.md`.

## Capabilities

### New Capabilities

- `portage-environment`: the host's effective Portage configuration as a
  structured, source-attributed listing — the scope rule, raw values with
  empty-values-shown, source labels, and the exclusions of
  process-environment noise and PORTAGE_REPOSITORIES.

### Modified Capabilities

None. The tool follows the existing `query-conventions` requirements (deterministic
sorting; output hides nothing; no pagination because the list is bounded; no
progress signalling because the call is fast) without changing them.

## Impact

- `src/mcp_gentoo/portage_read.py`: new environment-report function and types —
  inside the sanctioned Portage-import boundary (ADR 0003); the boundary audit
  test needs no change.
- New tool module (name fixed in design) plus registration in
  `src/mcp_gentoo/server.py`.
- `docs/portage-api-traps.md`: two new traps (NameError on missing-key reads;
  the deprecated, broken `mygcfg`).
- `TODO.md`: already records the two deferred tools (structured repositories;
  environment header with version/profile/kernel-gcc).
- Conventions touched: Portage access (typed facade, ADR 0003); secrets — the
  report surfaces config values as they are, and some legitimate values may
  contain credentials (fetch-command URLs, elog mail URIs). This is a deliberate
  decision: the client is the administrator's own token-authenticated agent and
  the "hides nothing" convention wins over speculative redaction. Logging,
  packaging, deployment: unchanged.
- Tests: unit tests exercise the scope and shaping logic against injected fake
  settings (Gentoo-independent); integration coverage runs against real Portage.