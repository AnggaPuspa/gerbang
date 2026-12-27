# Deploy the gateway

The gateway is the `gateway` service of the root `docker-compose.yml`. The general procedure is in [Getting started](../../../../docs/getting-started.md) and [Deploy on Coolify](../../../../deploy/coolify.md). This page covers what is specific to the gateway.

## Required values

`PUBLIC_BASE_URL`, `OWNER_PASSWORD_HASH`, `SESSION_SECRET` and the Hindsight tenant key (the gateway receives it as `UPSTREAM_API_KEY`). Compose stops with a message when one is missing. See the [configuration reference](../reference/configuration.md).

Create the owner password hash. The command asks for the password twice (12 characters or more, not echoed) and prints `scrypt:32768:8:1:<salt>:<hash>`. The format uses colons only, so it is safe in `.env` and in compose.

```bash
cd services/gateway && python3 -m gateway.hashpw
```

Create `SESSION_SECRET` with `openssl rand -hex 32` and each static key with `openssl rand -hex 24`.

## State volume

`/state` is the `gateway-state` named volume. The image creates `/state` owned by uid 1000, so a new volume is writable. The container path is literal because Coolify rejects variables there.

## Reverse proxy

The compose file publishes `127.0.0.1:8000` only. Put a TLS proxy in front. The proxy must not buffer `text/event-stream` responses and needs a long enough idle timeout (see [Unverified items](../explanation/unverified.md)). Set `TRUST_PROXY=true` only when the proxy sets `X-Forwarded-For` and the container cannot be reached around it. The example override `deploy/compose.traefik.example.yml` does this for Traefik.

## Verify

```bash
PUBLIC_BASE_URL=https://mcp.example.com scripts/smoke.sh
```

The script prints the `/health` response, the `401` challenge for `POST /mcp` without a token, both metadata documents, and a test DCR registration. Set `STATIC_KEY` to also run `tools/list` with a static key.

## Optional: LMS tools through the drive service

Skip this section to keep the gateway exactly as it is. Deploy in this order:

1. **Start the drive profile first** (`docker compose --profile drive up -d`) with `DRIVE_MCP_TOKEN` set. Its default `MCP_ALLOWED_HOSTS` already contains `drive`, the compose service name.
2. **Set `DRIVE_UPSTREAM_ENABLED=true`** in `.env` and run `docker compose up -d`. The gateway refuses to start when the URL or token is missing. Compose fills `DRIVE_UPSTREAM_MCP_URL` (`http://drive:8000/mcp`) and `DRIVE_UPSTREAM_TOKEN` (from `DRIVE_MCP_TOKEN`).
3. **Refresh or reconnect the connector** in ChatGPT or Claude, because clients cache the tool list (see [connect clients](connect-clients.md#lms-tools)).
4. **Run the manual end-to-end checklist** in [connect clients](connect-clients.md#manual-end-to-end-check).

Settings (all other variables have working defaults, see the [configuration reference](../reference/configuration.md#drive-upstream-and-lms-tools)):

| Where | Variable | Value |
|---|---|---|
| Gateway | `DRIVE_UPSTREAM_ENABLED` | `true` |
| Drive and gateway | `LMS_ENABLED` | `true` (live tools also need the token below) |
| Drive | `LMS_WS_TOKEN`, `LMS_BASE_URL` | Moodle web service token of the user and the https base URL. They stay on the drive service, never on the gateway. See [LMS (Moodle)](../../../../docs/lms-moodle.md). |
| Drive and gateway | `LMS_GRADES_ENABLED` | Optional, default `false`. `lms_nilai` exists only when `true`. |
| Gateway | `LMS_TOOL_ALLOWLIST` | `lms_jadwal,lms_tugas,lms_cari_materi,lms_status,lms_tugas_detail,lms_baca_materi,lms_materi_baru,lms_pengumuman,lms_quiz` (add `lms_nilai` only if you want grades) |

The gateway default allowlist stays the 4 snapshot tools. The six live tool names are already in `LMS_TOOL_LIVE` by default, so they use the 10 per minute live bucket and `openWorldHint: true` once you add them to the allowlist. A tool that the drive service offers but the allowlist does not name is never listed or forwarded.

> [!WARNING]
> The drive service has DNS rebinding protection. It answers **HTTP 421** for any `Host` header that is not in its `MCP_ALLOWED_HOSTS`. The compose default is `drive,localhost,127.0.0.1`. If you set `MCP_ALLOWED_HOSTS` yourself, keep `drive` in the list. Never use the public domain for the upstream URL, and never put the URL or token in a client.

Verify: the gateway logs no `drive upstream answered status 421` warning, and `tools/list` from a client shows the LMS tools (allow up to `DRIVE_LIST_CACHE_TTL` seconds). If the LMS tools are missing, see [Troubleshooting](../operations/troubleshooting.md#lms-tools-are-missing).

## Container facts

- Port `8000`, health check `GET /health`.
- Hardening in compose: `user: "1000:1000"`, `read_only: true`, a 16 MB `tmpfs` on `/tmp`, `cap_drop: ALL`, `no-new-privileges:true`, `mem_limit: 128m`.
- `TRUST_PROXY` is `false` unless you set it.

Next: [connect clients](connect-clients.md).
