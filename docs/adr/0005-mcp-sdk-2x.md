# 0005. The official `mcp` SDK 2.x is the only MCP implementation

The project depends on `mcp>=2.3,<3`, the official SDK. The 2.x line
implements the OAuth 2.1 resource-server half natively — a token verifier plus
`AuthSettings` — publishes protected-resource metadata, and tracks the current
protocol revision, so the authorization middleware is not hand-rolled.

Consequences:

- The Python floor is `>=3.12`: the SDK needs >= 3.11, and system Portage
  site-packages exist for 3.12–3.14, so the floor keeps the development venv
  finding a matching `portage` across Portage upgrades.
- Authorization is an HTTP concern; a stdio transport would bypass it, which
  the server's credential model does not allow.