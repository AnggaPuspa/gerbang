# Troubleshooting

Each entry lists the symptom, the cause, and the fix.

## "Klien tidak dikenal" on the gateway page

The page text "Klien tidak dikenal." means "Unknown client."

- **Cause:** the `client_id` is not registered (DCR), or the client document (CIMD) was rejected. A rejected document logs `cimd fetch rejected`. Reasons: `client_id` does not equal the document URL, a `redirect_uri` is not allowed, a shared-secret authentication method is declared, `private_key_jwt` is used without a valid https `jwks_uri` and without `none`, the document is too large, or the host is blocked by SSRF protection.
- **Fix:** correct the client document or registration. If the redirect URI is the problem, see [Redirect rejected](#redirect-rejected-by-the-allowlist). A DCR client that never received a token is deleted after `DCR_CLIENT_EXPIRY_DAYS`, so register again.

A related page text is "redirect_uri tidak cocok dengan klien." (redirect_uri does not match the client): the `redirect_uri` in the request is not registered for the client, or it is not allowed by the allowlist.

## `/token` returns `invalid_client`

- **Cause:** client authentication failed. The log line `client assertion rejected: <reason>` shows why: `bad signature`, `aud mismatch`, `jti replay`, `jwks unavailable`, and so on. The log never contains the assertion, the JWKS, or tokens.
- **Fix:** act on the reason. For `aud mismatch`, the accepted values are `${PUBLIC_BASE_URL}/token` and `${PUBLIC_BASE_URL}`. For `jwks unavailable`, check that the `jwks_uri` is a reachable public https URL.

## Redirect rejected by the allowlist

- **Symptom:** `/register` answers `invalid_client_metadata` with "redirect_uris missing or not allowed", or the authorize page rejects the redirect.
- **Cause:** the redirect URI does not match any prefix in `ALLOWED_REDIRECT_PREFIXES`. Remember that a non-empty `ALLOWED_REDIRECT_PREFIXES` **replaces** the built-in ChatGPT and OpenAI prefixes. Only loopback `http` redirects are always allowed.
- **Fix:** add the exact redirect prefix (https only), and keep the ChatGPT prefixes in the list if you still use ChatGPT. Set `ALLOW_ANY_HTTPS_REDIRECT=true` only if you accept any https redirect. See the [client guide](../guides/connect-clients.md).

## State folder not writable by uid 1000

- **Symptom:** the container exits at start or cannot open `/state/gateway.db`.
- **Cause:** the container runs as uid 1000 with a read-only root filesystem, and the host folder behind `./state` belongs to another user.
- **Fix:** run `chown 1000:1000 <state-folder>` on the host and redeploy.

## Startup error naming a variable

- **Cause:** a required variable is missing or invalid. The message names the variable, never its value.
- **Fix:** set it. `SESSION_SECRET` needs 32 or more characters. Every static key needs 24 or more. `PUBLIC_BASE_URL` must be https (http only for localhost) and have no trailing path.

## Pages render without styles or fonts

Open the browser console and look for "Refused to load".

- **Causes:** a proxy or Traefik adds its own `Content-Security-Policy` header (the browser applies all policies at once, so the result is the strictest), or `/static/` does not reach the gateway because of a routing rule.
- **Fix:** remove the extra header or fix the route. Do not loosen the CSP with `unsafe-inline`.

## Allow button does nothing

- **Cause:** the `redirect_uri` uses a different origin than the one shown in the "Redirect ke" row, or a browser extension blocks the navigation.
- **Fix:** check that the origins match and disable the extension.

## MCP calls hang or are cut off

- **Cause:** Traefik buffers `text/event-stream` responses or its idle timeout is too short.
- **Fix:** disable buffering for the route and raise the idle timeout. SSE behavior in a real Traefik is not verified.

## LMS tools are missing

- **Symptom:** the client lists only the memory tools, and the gateway log has `drive tool list unavailable; serving Hindsight tools only`.
- **Cause 1, HTTP 421:** the log line before it says `drive upstream answered status 421`. Drive's DNS rebinding check rejected the internal host name because it is not in Drive's `MCP_ALLOWED_HOSTS` (the code default has no internal name; the compose default is `drive,localhost,127.0.0.1`). If you set `MCP_ALLOWED_HOSTS` yourself, keep `drive` in it and run `docker compose --profile drive up -d`.
- **Cause 2, 401 or 403:** `DRIVE_UPSTREAM_TOKEN` differs from Drive's `DRIVE_MCP_TOKEN`.
- **Cause 3, no connection:** `DRIVE_UPSTREAM_MCP_URL` uses a name that does not resolve (the compose service is `drive`), the drive profile is not running, or the services do not share a Docker network. See [the deploy guide](../guides/deploy.md#optional-lms-tools-through-the-drive-service).
- **Cause 4, breaker open:** after `DRIVE_UPSTREAM_BREAKER_FAILURES` consecutive failures the gateway stops calling Drive for `DRIVE_UPSTREAM_BREAKER_SECONDS` seconds. It recovers by itself.
- **Cause 5, client cache:** the gateway lists the tools but the client shows an old list. Refresh or reconnect the connector.
- **Cause 6, allowlist:** a tool missing from `LMS_TOOL_ALLOWLIST` is hidden. Names are case-sensitive.

An LMS tool call that fails returns the message "Layanan LMS sedang tidak tersedia, coba lagi nanti." as a tool error. "Terlalu banyak permintaan LMS" means the per-client rate limit was hit, and the message gives the seconds to wait.

## Verify a deployment

Run `PUBLIC_BASE_URL=https://mcp.example.com scripts/smoke.sh`. See [Deploy the gateway](../guides/deploy.md).
