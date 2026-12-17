# 0031. Timestamps are host-local with offset

The server reported timestamps under two conflicting conventions: most tools
rendered ISO-8601 UTC ("the project's timestamp convention"), while
`session-history` rendered host-local time with an offset so a human could read
the timeline. A client had to reconcile two clocks across responses. The
maintainer settled it on one — every reported timestamp is host-local with an
explicit UTC offset, so a human reading any response sees the host's own clock.
This was a clean pre-release switch (the project was not deployed), and storage
was already epoch everywhere, so only rendering and input parsing changed — no
migration. The `local-time-convention` change records the implementation.

What this commits to:

- **One renderer, host-local with offset.** Every timestamp the server reports
  renders in the host system timezone with an explicit UTC offset
  (`2026-12-17T14:30:00+03:00`) at second precision, through a single shared
  helper, `src/mcp_gentoo/timestamps.py` — mirroring `session_journal`'s
  existing local-time rendering. The nine per-module `_iso`/`_iso_utc` UTC
  renderers are replaced by delegation to it, so the convention has one source
  of truth instead of nine copies.
- **Storage stays epoch.** The vdb `BUILD_TIME`, the emerge-log epoch prefixes,
  and the session-journal microsecond ids are never touched; the helper is the
  one place that turns an epoch into the string a client sees.
- **Naive time-window input is host-local.** `package_history`'s `since`/`until`
  honor an explicit offset (or `Z`) as the instant it states; a naive value is
  read as host-local time and a date-only value means that day's midnight in the
  host's timezone. This mirrors the output convention — the archived
  `add-history-time-filter` design flagged the naive-as-UTC surprise for a
  host-local client; this resolves it in the direction the convention now runs.
- **A DST edge resolves through the system timezone.** A naive input landing in
  a fall-back fold or a spring-forward gap is resolved by `astimezone()` under
  the host's rules — the same class of ambiguity session ids already carry, and
  the offset in the output keeps each rendered instant unique.
- **"Local" is the host system timezone, not a config knob.** The daemon reports
  on the host it runs on, so a configurable timezone would add operational
  surface for no benefit.