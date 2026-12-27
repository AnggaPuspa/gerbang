# Deploy on Coolify

Run the root `docker-compose.yml` as a Docker Compose resource. Coolify provides the domain and HTTPS through its proxy, so you do not need the Traefik override file.

Based on the [Coolify Docker Compose documentation](https://coolify.io/docs/knowledge-base/docker/compose) (read while writing this guide). **Not verified on a running Coolify instance**: no Docker host was available during development. Check each step against your Coolify version.

## 1. Create the resource

1. In your project choose **Add resource**, then **Docker Compose** from a Git repository (build pack Docker Compose) with `https://github.com/AnggaPuspa/gerbang`. Use `/docker-compose.yml` as the compose location.
   Alternative: **Docker Compose Empty** and paste the contents of `docker-compose.yml`. Then the `build:` entries do not apply, so the images `ghcr.io/anggapuspa/gerbang-*` must exist (published releases only).
2. Coolify loads the definition and lists the services: `hindsight`, `gateway`, and the profile services `drive` and `bot`. Coolify does not take a `--profile` option in the UI. If profile services are not started, copy the file into **Docker Compose Empty** and remove the `profiles:` lines of the services you want.

## 2. Environment variables

Open **Environment Variables**. Coolify reads every `${VAR}` of the compose file. Variables written as `${VAR:?...}` are marked required and block the deployment until you fill them in.

Set at least:

| Variable | Value |
|---|---|
| `HINDSIGHT_API_LLM_API_KEY` | Key of your LLM provider (and `HINDSIGHT_API_LLM_PROVIDER` if not `openai`) |
| `HINDSIGHT_API_TENANT_API_KEY` | `openssl rand -hex 32` |
| `SESSION_SECRET` | `openssl rand -hex 32` |
| `OWNER_PASSWORD_HASH` | Output of `python3 -m gateway.hashpw` (run it in `services/gateway` on any machine). It has no `$`, paste it as is. |
| `PUBLIC_BASE_URL` | The https URL of the gateway, the same as the domain you set in step 4 |

For the drive and bot services also set `DRIVE_MCP_TOKEN` (`openssl rand -hex 32`), `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USER_ID`. All other variables are listed in [`.env.example`](../.env.example) with their defaults. Leave the rest empty.

## 3. Persistent storage

The compose file declares named volumes, so Coolify keeps them across deployments:

| Volume | Container path | Service |
|---|---|---|
| `hindsight-data` | `/home/hindsight/.pg0` | hindsight |
| `gateway-state` | `/state` | gateway |
| `drive-data`, `drive-state` | `/drive`, `/state` | drive |
| `drive-data`, `bot-state`, `drive-state` | `/data/drive`, `/state`, `/data/drive-state` | bot |

Container paths are literal on purpose. Coolify accepts variables in the host side of a volume, not in the container side. If you want your own host folder for the drive files, replace `drive-data:/drive` with `${DRIVE_HOST_PATH}:/drive` in your copy and make the folder owned by uid 1000 (`chown -R 1000:1000 <folder>`). Back up as described in [Backup and restore](../docs/backup-restore.md).

## 4. Domain and HTTPS

1. Open **Domains**, add a domain, choose the service **gateway**, and enter the URL with the internal port: `https://mcp.example.com:8000` (use your own domain). The port suffix tells Coolify's proxy which container port receives the traffic. The public URL still uses port 443.
2. Point the DNS record of that domain to your server.
3. Set `PUBLIC_BASE_URL` to the same URL **without** the port: `https://mcp.example.com`.
4. For drive preview links add a second domain for the service **drive** (port 8000), and set `DRIVE_PUBLIC_BASE_URL` to it. Add that host to `MCP_ALLOWED_HOSTS`.

HTTPS is required. ChatGPT and Claude only connect to https URLs, and the gateway refuses an `http://` `PUBLIC_BASE_URL` except for localhost. Do not add a domain for `hindsight`: the memory server must stay private.

Set `TRUST_PROXY=true` (the proxy sets `X-Forwarded-For`). The compose file publishes the gateway and drive on `127.0.0.1` only, so the host port does not expose them, but it can clash with another service on the same port. Change `GATEWAY_HOST_PORT` or `DRIVE_HOST_PORT` if the deployment reports a port conflict.

## 5. Health checks

Every service defines a `healthcheck` in the compose file, which Coolify uses for user-defined compose resources. `gateway` waits until `hindsight` is healthy. The first Hindsight start can take a few minutes (the check allows 180 seconds). The bot has no HTTP port: its check confirms the process runs and its database opens.

## 6. Deploy and verify

1. Deploy. Watch **Runtime Logs** until `hindsight` and `gateway` are healthy.
2. `curl https://mcp.example.com/health` returns `{"status":"ok"}`.
3. Connect a client: [Connect clients](../docs/connect-clients.md).

## Updates

Redeploy after changing variables. To change Hindsight, raise `HINDSIGHT_VERSION` on purpose and read its release notes first. Take a backup before.

## Known gaps

- Profiles in the Coolify UI (step 1) are unverified.
- The Coolify proxy handling of long `text/event-stream` responses was not tested. If MCP calls hang, raise the proxy timeout.
- Compose network name: Coolify creates its own network for the resource. Service names (`hindsight`, `drive`) resolve inside it, which is what the compose file relies on.
