# Connect clients

Connect an AI client to the gateway. The MCP server URL is always `${PUBLIC_BASE_URL}/mcp` (for example `https://mcp.example.com/mcp`).

The gateway supports two ways to authenticate:

- **OAuth 2.1** with PKCE `S256`, using Dynamic Client Registration (DCR) or Client ID Metadata Documents (CIMD). OAuth clients see only the tools in `TOOL_ALLOWLIST` (`list_banks`, `recall`, `reflect` by default, read-only).
- **Static bearer keys** from `STATIC_API_KEYS`, sent as `Authorization: Bearer <static-key>`. By default (`STATIC_KEY_TOOL_POLICY=allowlist`) the client follows the same allowlist. With `full` it sees all tools, including destructive ones.

The gateway has no client-specific code for Claude or Gemini. They work, if at all, through the generic paths above. Steps that were not tested against the real client are marked **Not verified**.

> [!WARNING]
> `ALLOWED_REDIRECT_PREFIXES` **replaces** the built-in defaults. In `gateway/config.py` the code uses the list from the variable when it is not empty, and falls back to `DEFAULT_REDIRECT_PREFIXES` only when the variable is empty. If you add the Claude callback, also list the ChatGPT and OpenAI prefixes again when ChatGPT must keep working. Every prefix must start with `https://`. Loopback `http://localhost`, `http://127.0.0.1`, and `http://[::1]` redirects are always allowed.

Built-in redirect defaults (used only when `ALLOWED_REDIRECT_PREFIXES` is empty):

- `https://chatgpt.com/connector_platform_oauth_redirect`
- `https://chatgpt.com/connector/oauth/`
- `https://platform.openai.com/apps-manage/oauth`

A redirect URI matches a prefix when it is equal, or when it continues with `/` or `?` after the prefix (or the prefix ends in `/`).

## LMS tools

When the operator enables the drive upstream (`DRIVE_UPSTREAM_ENABLED=true`, see [Deploy the gateway](deploy.md#optional-lms-tools-through-the-drive-service)), OAuth clients see the LMS tools next to the memory tools, with no change in the client setup. The default tools are:

- Snapshot tools (read the synced copy, 30 calls per minute per client): `lms_jadwal`, `lms_tugas`, `lms_cari_materi`, `lms_status`.
- Live tools (read the LMS directly, 10 calls per minute per client, enabled by adding them to `LMS_TOOL_ALLOWLIST` and by enabling the live LMS client on Drive): `lms_tugas_detail`, `lms_baca_materi`, `lms_materi_baru`, `lms_pengumuman`, `lms_quiz`, and `lms_nilai` (grades, only when the owner enables it on Drive and lists it).

All LMS tools are read-only. There is no tool that submits an assignment or changes anything in the LMS. Static keys with `STATIC_KEY_TOOL_POLICY=full` do not get the LMS tools.

Clients cache the tool list. After the operator changes the drive settings, the gateway serves the new list within `DRIVE_LIST_CACHE_TTL` seconds (default 60), but the client may keep the old list until you refresh or reconnect the connector (in ChatGPT: open the connector settings and refresh the tools, or remove and re-add it). No new sign-in is needed, because the OAuth scope stays `mcp`.

If the LMS service is down, the memory tools keep working, the LMS tools disappear from the list, and a call to an LMS tool returns a short Indonesian error message instead of an HTTP error.

### Manual end-to-end check

1. Connect ChatGPT or Claude to `${PUBLIC_BASE_URL}/mcp` and confirm the tool list shows the memory tools and the LMS tools.
2. Ask the four questions and check that each uses an LMS tool: the schedule for this week, the open assignments, the materials for a course, and the sync status.
3. Ask the client to submit an assignment. It must answer that it has no tool for that. No submit tool exists.
4. Ask a memory question (`recall`) and confirm the memory tools still work.
5. With stage 2 enabled, ask for the details of one assignment and for the open quizzes. Repeat a live tool more than 10 times in a minute and confirm the client gets a rate limit message.
6. In the gateway logs, confirm one `tools/call` audit line per call with `upstream` `drive` for LMS tools. The lines contain no arguments or results.

## ChatGPT

1. In ChatGPT open **Settings → Connectors → Advanced → Developer mode** and turn it on. Then create a new connector.
2. Enter the MCP server URL `${PUBLIC_BASE_URL}/mcp` (for example `https://mcp.example.com/mcp`). Set authentication to **OAuth**.
3. Choose the client registration mode:
   - **CIMD:** ChatGPT sends a `client_id` that is the URL of its client document (`https://chatgpt.com/oauth/client.json`). The gateway fetches the document safely and advertises `client_id_metadata_document_supported: true`.
   - **DCR:** ChatGPT calls `/register` once and uses the returned `client_id`.
   - The ChatGPT CIMD document uses `token_endpoint_auth_method: private_key_jwt` with a `jwks_uri`, and lists `none` in `token_endpoint_auth_methods_supported`. The gateway accepts both. When `/token` carries a `client_assertion` (RFC 7523), the gateway verifies it with the public key from `jwks_uri` (RS256 or ES256, `iss` and `sub` equal to `client_id`, `aud` equal to `${PUBLIC_BASE_URL}/token` or `${PUBLIC_BASE_URL}`, `exp` required, `jti` single use). Without a `client_assertion`, a client that lists `none` is still accepted with PKCE S256. A client that lists only `private_key_jwt` must send the assertion. Shared-secret methods (`client_secret_*`) are rejected for CIMD clients.
4. The browser opens the gateway login page. Enter the owner password, check the client name, the redirect host, and the resource, then approve.
5. The redirect URIs allowed by default are `https://chatgpt.com/connector_platform_oauth_redirect` (used because the gateway advertises `authorization_response_iss_parameter_supported: true`), `https://chatgpt.com/connector/oauth/` (prefix, callback-ID mode), and `https://platform.openai.com/apps-manage/oauth`. If the connector page shows a different redirect URI, copy it exactly and add it to `ALLOWED_REDIRECT_PREFIXES`. DCR for any other https redirect needs `ALLOW_ANY_HTTPS_REDIRECT=true`.
6. OAuth clients see only the tools in `TOOL_ALLOWLIST` (`list_banks`, `recall`, `reflect` by default), plus the LMS tools when the drive upstream is enabled.

Status: the code path is covered by tests. A real ChatGPT interoperability test has **not been verified**, see [Unverified items](../explanation/unverified.md).

## Claude (web and Desktop, custom connector)

Claude connects to remote MCP servers as a custom connector using OAuth. The gateway supports the protocol pieces Claude documents: DCR, CIMD with the `none` token endpoint auth method, and refresh token rotation. The gateway advertises both CIMD values (`client_id_metadata_document_supported` and `none` in `token_endpoint_auth_methods_supported`).

1. Add `https://claude.ai/api/mcp/auth_callback` to `ALLOWED_REDIRECT_PREFIXES`. List the ChatGPT prefixes too if you still use ChatGPT, because the variable replaces the defaults. Redeploy.
2. In Claude, add a custom connector with the URL `${PUBLIC_BASE_URL}/mcp`.
3. Sign in on the gateway login page and approve the client.

Callback URLs, from the [Claude connector authentication docs](https://claude.com/docs/connectors/building/authentication) (fetched while writing this guide):

| Surface | Callback | Source |
|---|---|---|
| claude.ai web, Desktop, mobile | `https://claude.ai/api/mcp/auth_callback` | Documented by Anthropic |
| Legacy claude.com callback | `https://claude.com/api/mcp/auth_callback` | Not verified. It was not found in the pages checked. |

Status: **Not verified.** The flow was not tested against the real Claude connector. Redirect matching is exact for the https callback, so a callback that differs from the one above is rejected.

## Claude Code

Claude Code can use OAuth or a static key.

**OAuth.** Claude Code uses a loopback redirect of the form `http://localhost:<port>/callback` with a port that changes per session. The gateway always allows loopback `http` redirects, so no allowlist change is needed. According to the [Claude Code MCP docs](https://code.claude.com/docs/en/mcp):

1. Add the server.

   ```bash
   claude mcp add --transport http gerbang https://mcp.example.com/mcp
   ```

2. Inside Claude Code run `/mcp`, select the server, and sign in in the browser. Use the owner password on the gateway page.

**Static key.** Pass the key as a header. Claude Code does not fall back to OAuth when an `Authorization` header is set.

```bash
claude mcp add --transport http gerbang https://mcp.example.com/mcp --header "Authorization: Bearer <static-key>"
```

Status: **Not verified** against this gateway. The commands come from the Claude Code documentation.

## Gemini CLI

Gemini CLI supports Streamable HTTP servers and custom headers, so the static key path should work. According to the [Gemini CLI MCP docs](https://geminicli.com/docs/tools/mcp-server/):

```bash
gemini mcp add --transport http --header "Authorization: Bearer <static-key>" gerbang https://mcp.example.com/mcp
```

Status: **Not verified** against this gateway. OAuth with Gemini CLI is **Not verified** and not documented here.

## Static-key clients (Cursor, Kiro, Telegram bot)

Send `Authorization: Bearer <static-key>` to `${PUBLIC_BASE_URL}/mcp`. No OAuth flow is involved. Keys come from `STATIC_API_KEYS`, with at least 24 characters each. Create one with `openssl rand -hex 24`.

Cursor, Claude, and the Telegram bot can use static keys. By default (`STATIC_KEY_TOOL_POLICY=allowlist`) they get the same tools as OAuth clients. With `full` they see all tools, including destructive ones, so use it only for a key you fully trust.

## If sign-in fails

See [Troubleshooting](../operations/troubleshooting.md) for "Klien tidak dikenal", `invalid_client`, and redirect rejections.
