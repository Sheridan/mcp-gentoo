# 0019. Subprocess output is explicitly captured

The daemon spawns external commands — `emerge`, `systemctl`, `tar`, `zstd`, the
text converters, the toolchain probes. A spawn that leaves stdout or stderr
unassigned inherits the daemon's own streams: the child's output lands in the
journal unattributed, or into a pipe nobody is reading, where it can block.
[ADR 0002](0002-stderr-only-logging.md)'s "everything to stderr" was an attempt
at stream hygiene that attacked the wrong end — the real risk is the *child's*
streams, not the daemon's log destination, which
[ADR 0018](0018-service-logging.md) settles separately.

What this commits to:

- **Every spawn assigns both output streams.** A `subprocess.Popen` or
  `subprocess.run` call captures stdout and stderr explicitly — `PIPE` or
  `capture_output=True` when the output is read, `DEVNULL` when the stream is
  known to be unused — so nothing is inherited from the daemon. The output
  lands in a variable the code controls, or is deliberately discarded.
- **No implicit inheritance.** A stream left unassigned is a defect: the child
  would write to the daemon's stdout/stderr, outside the code's sight and
  lifetime. The audit is a review of every spawn site rather than a lint rule —
  the set is small, and each site needs a human to decide whether its output is
  read or discarded, which no ruff check can infer.

The one violation at adoption — `source_extraction.py`'s `tar` unpacker, which
assigned `stdin` and `stderr` but left `stdout` inherited — is fixed here
(`stdout=DEVNULL`; `tar -xf` extracts to the filesystem and writes nothing to
stdout).

Rejected alternatives:

- **A lint rule for unassigned streams** — the spawn sites are few and each
  needs a judgement call about whether output is read; ruff has no such check
  and the rule would not carry the intent.
- **Routing child output into the daemon's log** — the streams are often binary
  or high-volume (an archive, a SMART dump); capturing into a variable lets each
  caller decide what, if anything, to log.