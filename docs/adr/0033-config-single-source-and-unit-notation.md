# 0033. The configuration file is the single source of served values

Roughly twenty production defaults — timeouts, resource caps, the
pagination page size, the news language — lived as module constants
scattered across `src/`, invisible to operators and changeable only by
a code edit; the same default (`HEAD_TAIL_DEFAULT_LINES = 20`) existed
in three independent copies. The configuration file followed an
"optional sections, code defaults" philosophy, so two sources of truth
defined the served values, and they could drift silently. No release
exists yet, so the config surface could be made strict and complete at
zero migration cost. This change makes the file the single source.

What this commits to:

- **Every section and key is required.** The loader refuses to start on
  a missing or unsupported section or key, naming it; no code default
  is ever substituted for an absent setting. The shipped example
  (`deployment/config.example.toml`, which the ebuild installs as the
  production file) carries every supported key uncommented, valued, and
  commented, and a reconciliation test pins the loader's key set against
  the example in both directions so the two cannot drift.
- **Code keeps validation rules only** — types, ranges, and the same
  domains call-time enforcement uses (`default_limit` ≥ 1, counts ≥ 1,
  times positive) — never served values.
- **Tool arguments that carry a configured default become
  sentinel-based** (`limit`, `lines`, `read_news`'s `language`:
  `... | None = None`), resolved from the configuration at call time.
  MCP 2.x derives the input schema from the signature only, so a
  configured default cannot be shown in the schema; the honest schema
  says "optional, server-configured default", and every response echoes
  the value actually served.
- **The documented exceptions stay in code**, exhaustively: the
  bootstrap log level (it runs before the file is read), the
  configuration file's own path, the obviously-non-secret development
  placeholder credential, the security skeleton (the built-in
  protection minimum, the pattern length cap, the journal's file modes),
  and the five `MCP_GENTOO_*` environment seams with their fallbacks —
  the test-isolation backbone, deliberately untouched.

## The unit-suffix value notation

Byte-count and time settings are readable at a glance:

- **Byte counts** accept a plain integer (bytes) or a string carrying
  the case-sensitive suffix `k`, `M`, `G`, or `T` — 1024-based, the
  systemd and `du -h` precedent of SI letters with binary semantics.
- **Time values** accept a plain integer (seconds) or a string carrying
  `s`, `m`, `h`, `d`, `w`, or `y` (w = 7 days, y = 365 days;
  approximations — these are config windows, not calendar arithmetic).
- **Counters** accept plain integers only.
- A plain integer is always the key's canonical unit. The suffix family
  must match the key's type: a wrong-family, unknown, or wrongly-cased
  suffix fails startup naming the key.

One table-driven parser in the loader normalizes everything to plain
integers at load time — `ServerConfig`, the startup bridges, and the
tool modules never see a string. The current defaults stay exactly
expressible (`"8M"` = 8388608), and the notation keeps the example
readable.

Superseded claims:

- The "optional sections, code defaults" philosophy — replaced by the
  strict single-source loader above.
- The three independent `HEAD_TAIL_DEFAULT_LINES` copies and the
  scattered `DEFAULT_*` serving-path constants — collapsed into one
  configuration key each, with the anchors removed.