# 0002. Logging goes to stderr only

The server runs as a systemd service; journald collects its stderr, and stray
stdout writes are untraceable in production. Therefore:

- All logging goes through a single handler on stderr.
- The level is read from the `MCP_GENTOO_LOG_LEVEL` environment variable,
  never hardcoded.
- All logging configuration lives in exactly one module,
  `src/mcp_gentoo/logging_setup.py`.

Ruff's `T20` rule catches `print()` in `src/` and `tests/`, but it cannot see
`logging.StreamHandler(sys.stdout)`. An audit test
(`tests/unit/test_logging_setup.py`) asserts that the root logger carries no
handler writing to stdout — and that injecting one turns the test red.

`tools/` is exempt from `T20`: CLI helpers legitimately write to stdout. The
daemon does not.