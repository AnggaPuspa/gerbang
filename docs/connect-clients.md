# Connect clients

The MCP URL of your deployment is `<PUBLIC_BASE_URL>/mcp`, for example `https://mcp.example.com/mcp`. Every client authenticates with OAuth 2.1 or with a static key from `STATIC_API_KEYS`. Verified status is stated per client.

| Client | Method | Status |
|---|---|---|
| ChatGPT (developer mode connector) | OAuth (DCR or CIMD) | Implemented and covered by tests. **Not verified** against the live ChatGPT. |
| Claude (web, Desktop, custom connector) | OAuth | Implemented. **Not verified** against the live client. |
| Claude Code | OAuth or static key | Commands from the Claude Code docs. **Not verified.** |
| Cursor, Kiro | Static key in an `Authorization` header | Standard MCP over HTTP. **Not verified** against these clients. |
| Gemini CLI | Static key | **Not verified.** OAuth with Gemini CLI is not documented here. |

The full per-client steps, redirect prefixes and troubleshooting are in the [gateway client guide](../services/gateway/docs/guides/connect-clients.md). Short versions:

## ChatGPT

1. Settings, Connectors, Advanced, turn on Developer mode, then create a connector.
2. URL: `<PUBLIC_BASE_URL>/mcp`. Authentication: OAuth.
3. The gateway login page opens. Enter the owner password and approve the client.

The ChatGPT redirect URIs are allowed by default. ChatGPT needs a public https URL and cannot reach `localhost`.

## Claude

1. Add `https://claude.ai/api/mcp/auth_callback` to `ALLOWED_REDIRECT_PREFIXES`. The variable replaces the built-in list, so repeat the ChatGPT prefixes if you use both (listed in the gateway guide).
2. Add a custom connector with the MCP URL, sign in, approve.

Claude Code:

```bash
claude mcp add --transport http gerbang https://mcp.example.com/mcp
# then run /mcp inside Claude Code and sign in
```

## Cursor and Kiro (static key)

Create a key (`openssl rand -hex 24`), put it in `STATIC_API_KEYS`, restart the gateway, then add an MCP server entry that sends the header:

```json
{
  "mcpServers": {
    "gerbang": {
      "url": "https://mcp.example.com/mcp",
      "headers": { "Authorization": "Bearer <static-key>" }
    }
  }
}
```

Cursor reads this from `.cursor/mcp.json`, Kiro from `.kiro/settings/mcp.json`. Check the current client documentation for the exact file and field names, they are not verified here. By default a static key follows the same read-only allowlist as OAuth clients (`STATIC_KEY_TOOL_POLICY=allowlist`). Use `full` only for a key you fully trust.

## Gemini CLI (unverified)

```bash
gemini mcp add --transport http --header "Authorization: Bearer <static-key>" gerbang https://mcp.example.com/mcp
```

## Allow clients to write memory

The default `TOOL_ALLOWLIST=list_banks,recall,reflect` is read-only. To let clients save memories, add `retain` and set a write bank policy:

```bash
TOOL_ALLOWLIST=list_banks,recall,reflect,retain
WRITE_BANK_ALLOWLIST=notes
```

Then run `docker compose up -d` to apply it.

## Revoke access

See [Revoke access](../services/gateway/docs/guides/revoke-access.md). Removing a static key from `STATIC_API_KEYS` and restarting the gateway revokes it at once.
