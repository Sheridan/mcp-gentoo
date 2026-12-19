# Tasks

## 1. Configuration loader: accept specific bind addresses

- [x] 1.1 Relax `_validate_host` in `src/mcp_gentoo/config.py`: accept `localhost` and any specific unicast IP address (IPv4 or IPv6, loopback or non-loopback); keep refusing wildcard addresses (`0.0.0.0`, `::`), IPv6 scope ids, hostnames other than `localhost`, and non-string values; update the refusal message so it describes the new rule instead of "loopback only". Fix the now-stale "non-loopback host" failure-cause wording in `src/mcp_gentoo/__main__.py`'s docstring. Verification: `uv run pytest tests/unit/test_config.py -q` passes with the tests from 1.2.
- [x] 1.2 Update the host-validation unit tests in `tests/unit/test_config.py`: `test_non_loopback_host_rejected` inverts — a specific non-loopback address (e.g. `10.0.0.16`) is accepted and returned unchanged; the wildcard, scope-id, and non-address rejection cases stay and expect the new error wording. Verification: `uv run pytest tests/unit/test_config.py -q` is green; the rejection cases still fail startup naming the key.

## 2. Transport security derived from the configuration

- [x] 2.1 Replace the `TRANSPORT_SECURITY` module constant in `src/mcp_gentoo/server.py` with a builder taking the validated `ServerConfig`: `allowed_hosts` = the loopback defaults plus `<configured host>:*`, `allowed_origins` = the loopback origins plus `http://<configured host>:*` (IPv6 literals bracketed via the existing `_url_host` helper); wire it into `build_http_app` (which already receives the config through `serve`); update the stale "loopback, as the loader guarantees" comment in `serve`'s docstring and keep the startup log line truthful (protection stays on for every accepted bind). Verification: update `test_transport_security_pinned_to_loopback` in `tests/unit/test_server.py` to assert the derivation — loopback config yields the unchanged loopback allowlist; `10.0.0.16` config yields loopback entries plus `10.0.0.16:*` (and the matching origin); `uv run pytest tests/unit/test_server.py -q` is green.

## 3. Integration coverage

- [x] 3.1 Update the `start_server` fixture docstring in `tests/integration/conftest.py`: the host must now be a specific address the loader accepts (loopback or not), not "loopback or startup fails". Verification: `uv run pytest tests/unit -q` stays green (no behavior change) and the docstring matches the new contract.
- [x] 3.2 Add a non-loopback bind case to `tests/integration/test_server_live.py`: discover a non-loopback IPv4 address of the running machine at runtime and skip the test when none exists; start the server bound to it and assert (a) the listening socket addresses that address, (b) a request with `Host: <addr>:<port>` and the valid credential reaches normal processing (not `421`/`403`), (c) a request with an unrelated `Host` still gets `421`. Keep the existing loopback socket tests unchanged for the default config. Verification: the suite runs in the QEMU integration tier (`make qemu_test`) — the new test executes there (the VM has a non-loopback address) and passes; `make check` stays green on the host.

## 4. Example configuration, docs, and ADR

- [x] 4.1 Update the `server.host` comment in `deployment/config.example.toml`: accepted values are `localhost` or a specific address; wildcards, scope ids, and hostnames are refused; a non-loopback value exposes the API to the network — the server carries no TLS, so protecting the address:port combination is the administrator's job. Verification: the strict-loader unit test that consumes the example (`tests/unit/test_config.py`) stays green; the shipped example still passes the loader unchanged in its key set.
- [x] 4.2 Update the prose that describes the posture: `docs/access.md` (the "Loopback-only bind" gate item becomes a configured-address bind; the risk callout stays; add the no-TLS exposure note), `docs/deployment.md` (the `server.host` table row), `INSTALL.md` (host guidance in "Configure the service" — the "may bind a non-loopback interface" statements become accurate; review the surrounding wording). Verification: `make doc` builds with `--strict`; manual review that no page still claims loopback-only binding.
- [x] 4.3 Write `docs/adr/0037-*.md` recording the policy reversal: the administrator-chosen bind address replaces the loopback-only posture; the evidence (fresh-install failure, docs already assuming non-loopback binds); the accepted risk (plaintext token on an untrusted network) and the mitigations that remain (token gate, derived Host/Origin filter, wildcard refusal, unchanged health route); the relation to ADR 0006, ADR 0014, and the mcp-server-base design decision 3. Verification: the ADR is numbered, short, and in English; `make doc` builds.

## 5. Final gate

- [x] 5.1 Run the full verification chain: `make check` (install, lint, typecheck, unit tests, doctor) exits 0, and the QEMU integration tier runs the updated suite green. Verification: both commands' expected outcomes observed; no MCP tool was added, renamed, or removed, so `tests/prompts/` and the README tools section need no update (confirmed by `uv run pytest tests/unit/test_prompt_coverage.py -q`).

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- The `push-and-pr` lifecycle action commits the archived change and its synced specs, pushes the branch, and opens the PR; merging stays human-only.