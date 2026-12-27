# Endpoints

HTTP paths served by the gateway on port `8000`.

| Path | Purpose |
|---|---|
| `/mcp` (and `/mcp/`) | MCP proxy. POST, GET, DELETE |
| `/.well-known/oauth-protected-resource` (also `/mcp`) | Protected Resource Metadata (RFC 9728) |
| `/.well-known/oauth-authorization-server` | Authorization Server Metadata (RFC 8414) |
| `/register` | Dynamic Client Registration (RFC 7591) |
| `/authorize` | Owner login, consent, authorization code issue |
| `/token` | Exchange code and refresh token |
| `/revoke` | Token revocation (RFC 7009) |
| `/health` | Health check |

Additional paths served by the code:

| Path | Purpose |
|---|---|
| `/static/{sub}/{name}` | Page assets (CSS, fonts, images) from a file list read at startup |
| `/favicon.ico`, `/favicon.svg`, `/apple-touch-icon.png`, `/icon-512.png` | Page icons |
| `/client-logo/{key}` | CIMD client logo, fetched and cached by the gateway |

`/.well-known/oauth-protected-resource/mcp` serves the same document as `/.well-known/oauth-protected-resource`.

`/mcp` serves the Hindsight tools. When `DRIVE_UPSTREAM_ENABLED=true` it also serves the allowlisted LMS tools: `tools/list` returns the Hindsight tools followed by the LMS tools sorted by name, and `tools/call` is routed by exact tool name. The client never talks to the Drive server and never sees its URL or token. The gateway writes one audit log line per `tools/call`.

Authentication on `/mcp`: a `Bearer` token that is an OAuth access token or a static key. A request without a valid token receives `401` with a `WWW-Authenticate` header that points to the protected resource metadata. See the [security model](../explanation/security-model.md).
