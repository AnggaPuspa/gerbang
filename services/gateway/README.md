# Second Brain MCP Gateway

An OAuth 2.1 gateway in front of the Hindsight MCP server, so AI clients such as ChatGPT can use your memory banks without sharing the upstream API key.

## Second Brain system overview

```mermaid
flowchart LR
    U([You]) -->|chat, files, voice| TG[Telegram]
    TG --> BOT[gerbang-bot]
    BOT -->|"/upload, MCP tools, create_preview_link"| DMCP[gerbang-drive]
    BOT -->|"mounted notes and _lms"| DRIVE[(Drive data folder)]
    DMCP <-->|read and write files| DRIVE
    DMCP -->|auto-ingest| HS[(Hindsight)]
    BOT -->|"recall, reflect, retain (append only)"| HS
    AI["AI clients: ChatGPT, Cursor, Kiro, other MCP clients"] -->|"OAuth or static key"| GW[gerbang-gateway]
    GW -->|MCP proxy| HS
    AI -.->|"MCP, bearer token"| DMCP
```

Second Brain is a personal knowledge system built from three services. The `gerbang-bot` repo is the Telegram front end: it captures notes, files and voice messages, syncs LMS data, and answers questions from memory. The `gerbang-drive` repo exposes the Drive data folder as MCP tools and a file preview web app, and it ingests notes and LMS files into Hindsight. The `gerbang-gateway` repo puts OAuth 2.1 and static bearer keys in front of the Hindsight MCP endpoint so AI clients can read and write memory. Files and notes land in the Drive folder, are ingested into Hindsight, and are then read by the bot and by AI clients.

**You are here:** `gerbang-gateway` - the authentication gateway between AI clients and Hindsight.

## How it works

The gateway is both the authorization server and the resource server (MCP spec 2025-06-18), and a Streamable HTTP reverse proxy. ChatGPT (Developer mode, custom connector) signs in with OAuth. Cursor, Claude, and the Telegram bot keep using static bearer keys. It runs as one Python container (Starlette, uvicorn, httpx) with SQLite in `/state` and `mem_limit: 128m`.

```mermaid
flowchart TB
    CG["ChatGPT<br/>OAuth 2.1 + PKCE"] --> T
    ST["Cursor, Claude, bot<br/>static Bearer key"] --> T
    T["Traefik (TLS)<br/>https://mcp.example.com"] --> GW
    subgraph GW["gerbang-gateway :8000"]
        direction TB
        W["/.well-known/*  /register"]
        A["/authorize  /token  /revoke"]
        M["/mcp (proxy + tool policy)"]
        D[("SQLite /state/gateway.db")]
    end
    GW -->|"Authorization: Bearer UPSTREAM_API_KEY (internal Docker network)"| HS["Hindsight MCP multi-bank<br/>http://hindsight-...:8888/mcp/"]
```

## Features

- OAuth 2.1 authorization code flow with PKCE `S256`, refresh token rotation, and token revocation.
- Client registration by Dynamic Client Registration (DCR) or Client ID Metadata Documents (CIMD, including `private_key_jwt`).
- Static bearer keys for clients without OAuth, with an optional tool allowlist.
- Tool policy for OAuth clients: allowlist, denylist, and an explicit `bank_id` on every write.
- Optional LMS tools (schedule, assignments, materials) served from gerbang-drive through the same endpoint. Off by default. See [Multi-upstream and LMS tools](docs/design.md#multi-upstream-and-lms-tools) and the [deploy guide](docs/guides/deploy-coolify.md#optional-lms-tools-through-the-drive-upstream).
- Styled login, consent, and error pages served from the gateway itself (no CDN, no JavaScript).
- Hardened container: user 1000, read-only filesystem, all capabilities dropped.

## Prerequisites

- Docker with Compose, or Python 3.12 for local runs.
- A running Hindsight MCP server reachable from the gateway container, and its tenant API key.
- A public domain with DNS pointing to your server and Traefik for TLS (Coolify provides both).

## Quick start (local)

1. Install the dependencies in a virtual environment.

   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements-dev.txt
   ```

2. Create the owner password hash. The command asks twice for a password of at least 12 characters and prints a `scrypt:...` value.

   ```bash
   .venv/bin/python -m gateway.hashpw
   ```

3. Export the four required variables. `UPSTREAM_API_KEY` is a placeholder here, so tool calls will not reach a real Hindsight.

   ```bash
   export PUBLIC_BASE_URL=http://localhost:8000
   export OWNER_PASSWORD_HASH='<scrypt-hash-from-step-2>'
   export SESSION_SECRET='<random-string-of-at-least-32-characters>'
   export UPSTREAM_API_KEY='<your-hindsight-api-key>'
   export STATE_DIR=./state-local
   mkdir -p "$STATE_DIR"
   ```

4. Start the gateway.

   ```bash
   .venv/bin/uvicorn --factory gateway.app:create_app --port 8000
   ```

5. Check it from another terminal. `/health` returns `{"status":"ok"}` and `/mcp` without a token returns `401`.

   ```bash
   curl -i http://localhost:8000/health
   curl -i -X POST http://localhost:8000/mcp -H 'Content-Type: application/json' -d '{}'
   ```

Run the tests with `.venv/bin/python -m pytest -q`. See [Development](docs/getting-started/development.md) for the code layout.

## Configuration

The gateway reads all settings from environment variables and refuses to start when a required one is missing or invalid. Error messages name the variable, never its value.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `PUBLIC_BASE_URL` | yes | none | Public URL without a trailing slash. It becomes the issuer. The resource is `${PUBLIC_BASE_URL}/mcp`. |
| `OWNER_PASSWORD_HASH` | yes | none | scrypt hash of the owner password (`python -m gateway.hashpw`). |
| `SESSION_SECRET` | yes | none | At least 32 characters. Signs the session cookie. |
| `UPSTREAM_API_KEY` | yes | none | Hindsight tenant API key. Sent only to the upstream. |
| `STATIC_API_KEYS` | no | empty | Comma-separated static keys for non-OAuth clients, 24 characters minimum each. |
| `STATIC_KEY_TOOL_POLICY` | no | `full` | `full` or `allowlist`. |
| `UPSTREAM_MCP_URL` | no | built-in Hindsight URL | Multi-bank MCP endpoint. Set it to your Hindsight container. |
| `ALLOWED_REDIRECT_PREFIXES` | no | three ChatGPT/OpenAI prefixes | Replaces the built-in list when set. |
| `TRUST_PROXY` | no | `false` (compose: `true`) | Read the client IP from the last `X-Forwarded-For` hop. |

The full table of all 51 variables is in the [configuration reference](docs/reference/configuration.md).

## Deploy to Coolify

The production owner runs this gateway at `gerbang.example.com`. The compose file and examples use the placeholder `mcp.example.com`. Replace it with your own domain.

1. Create an `A` or `AAAA` DNS record for your domain that points to the server IP.
2. Create a Docker Compose resource from this repository. Leave the Coolify domain field empty, because the Traefik labels in `docker-compose.yml` route the traffic.
3. Prepare the state folder on the host. The container runs as uid 1000, so the host folder behind `./state` must belong to it.

   ```bash
   chown 1000:1000 <state-folder>
   ```

4. Make sure the external networks `coolify` and the Hindsight network exist, and replace `mcp.example.com` in the Traefik labels with your domain. Adjust the second network name and the default `UPSTREAM_MCP_URL` host if your Hindsight install differs. Use `<hindsight-container-name>` as the host of your Hindsight container.
5. Set the four required variables in Coolify. Generate `SESSION_SECRET` with `openssl rand -base64 48` and each static key with `openssl rand -hex 24`.
6. Deploy, then verify the gateway. The smoke script checks `/health`, the `401` challenge, both metadata documents, and DCR.

   ```bash
   PUBLIC_BASE_URL=https://mcp.example.com scripts/smoke.sh
   ```

> [!WARNING]
> Coolify rejects variables in the container path of a volume definition. The compose file uses the literal `./state:/state` for this reason.

Traefik must not buffer `text/event-stream` responses and needs a long enough idle timeout. The full procedure is in the [Coolify deployment guide](docs/guides/deploy-coolify.md).

## Usage: connect clients

Use `${PUBLIC_BASE_URL}/mcp` as the MCP server URL.

- **ChatGPT:** Settings, Connectors, Advanced, Developer mode. Create a connector with the MCP URL and authentication **OAuth**. Sign in on the gateway page with the owner password and approve the client. OAuth clients see only `list_banks`, `recall`, `reflect`, and `retain`.
- **Claude (custom connector), Claude Code, Gemini CLI:** supported by the generic OAuth 2.1 or static key code paths, but not verified against the real clients. Claude needs its callback in `ALLOWED_REDIRECT_PREFIXES`.
- **Cursor, Claude, Telegram bot:** send `Authorization: Bearer <static-key>` to the MCP URL. With `STATIC_KEY_TOOL_POLICY=full` they see every tool, including destructive ones.

> [!NOTE]
> Setting `ALLOWED_REDIRECT_PREFIXES` replaces the built-in ChatGPT and OpenAI prefixes. Include them again if ChatGPT must keep working.

Step-by-step instructions are in the [client connection guide](docs/guides/connect-clients.md).

### Revoking access

Run these commands in the container to revoke all tokens and sessions.

```bash
docker exec <container> python -m gateway.admin revoke-all
docker exec <container> python -m gateway.admin revoke-all --delete-clients
docker exec <container> python -m gateway.admin purge
```

To revoke one client, send its token to `/revoke`. To remove a static key, delete it from `STATIC_API_KEYS` and redeploy. If the owner password leaks, change `OWNER_PASSWORD_HASH` and `SESSION_SECRET`, redeploy, then run `revoke-all`. Details are in [Revoking access](docs/guides/revoke-access.md).

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Gateway page says "Klien tidak dikenal" (unknown client) | The client document was rejected or the `client_id` is not registered. Log shows `cimd fetch rejected`. | Check that `client_id` equals the document URL, the redirect URI is allowed, and the host is public. |
| `/token` returns `invalid_client` | Client authentication failed. For CIMD clients the log shows `client assertion rejected: <reason>`. | Read the reason in the log (`bad signature`, `aud mismatch`, `jti replay`, `jwks unavailable`). |
| `/register` returns `invalid_client_metadata` with "redirect_uris missing or not allowed" | The redirect URI is not in the allowlist. | Add its prefix to `ALLOWED_REDIRECT_PREFIXES` (remember it replaces the defaults) or set `ALLOW_ANY_HTTPS_REDIRECT=true`. |
| Container exits or the database cannot open | `/state` is not writable by uid 1000. | Run `chown 1000:1000 <state-folder>` on the host, then redeploy. |
| Container refuses to start | A required variable is missing or invalid. The error names the variable. | Fix that variable. `SESSION_SECRET` needs 32 or more characters. |
| Login page is unstyled | A proxy added its own `Content-Security-Policy` header, or `/static/` does not reach the gateway. | Remove the extra header or fix routing. Do not add `unsafe-inline`. |
| MCP calls hang or cut off | Traefik buffers `text/event-stream` or idles too early. | Disable buffering for the route and raise the idle timeout. |
| LMS tools do not appear (drive upstream on) | Drive answers HTTP 421 because its `MCP_ALLOWED_HOSTS` lacks the internal host name, or the token or URL is wrong. | Add the internal name (for example `drive-mcp`) to Drive's `MCP_ALLOWED_HOSTS`. See the [deploy guide](docs/guides/deploy-coolify.md#optional-lms-tools-through-the-drive-upstream). |

More cases are in [Troubleshooting](docs/operations/troubleshooting.md).

## Documentation

- [Documentation index](docs/README.md): all documents by type.
- [System overview](docs/system-overview.md): how the three Second Brain services fit together.
- [Development](docs/getting-started/development.md): local setup, tests, code layout.
- [Coolify deployment](docs/guides/deploy-coolify.md): the full deploy procedure.
- [Client connection guide](docs/guides/connect-clients.md): ChatGPT, Claude, Claude Code, Gemini CLI, static keys.
- [Revoking access](docs/guides/revoke-access.md): tokens, clients, keys, leaked password.
- [OAuth page customization](docs/guides/customize-oauth-pages.md): fonts, logo, visual check.
- [Configuration reference](docs/reference/configuration.md): every variable.
- [Endpoint reference](docs/reference/endpoints.md): every HTTP path.
- [Security model](docs/explanation/security-model.md), [residual risks](docs/explanation/residual-risks.md), [unverified items](docs/explanation/unverified.md), [OAuth pages](docs/explanation/oauth-pages.md).
- [Troubleshooting](docs/operations/troubleshooting.md): symptoms, causes, fixes.
- [Design](docs/design.md) and [threat model](docs/threat-model.md): original design records (in Indonesian).
- [Migration map](docs/readme-migration-map.md): where each section of the old README went.

## Security notes and license

- Treat static keys like passwords. A static key with the `full` policy can run destructive tools.
- Keep the container off the public internet when `TRUST_PROXY=true`. The gateway trusts `X-Forwarded-For`.
- Never commit `.env`, the owner password hash, or keys.

This project is MIT licensed, see the root `LICENSE`. Third-party notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
