# Logging

The rule: **stderr only.** The server runs as a systemd service; journald
collects its stderr, and stray stdout writes are untraceable in production.

Three mechanisms enforce it (design decision 6 in
`openspec/changes/add-project-foundation/design.md`):

1. **One setup module.** All logging configuration lives in
   `src/mcp_gentoo/logging_setup.py` — the only place in `src/` that touches
   logging. Call `setup_logging()` once at startup; never configure handlers
   anywhere else.
2. **Level from the environment.** The level is read from the
   `MCP_GENTOO_LOG_LEVEL` environment variable (default `INFO`), never
   hardcoded. An invalid value fails loudly at startup.
3. **An audit, because `T20` is not enough.** Ruff's `T20` rule catches
   `print()`, but it cannot see `logging.StreamHandler(sys.stdout)`. The unit
   test in `tests/unit/test_logging_setup.py` asserts that the root logger
   carries no handler writing to stdout — and that injecting one turns the
   test red.

`tools/` is exempt from `T20`: those are CLI helpers whose whole job is
writing to stdout. The daemon is not.