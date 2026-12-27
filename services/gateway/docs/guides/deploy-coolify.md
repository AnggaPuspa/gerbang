# Deploy to Coolify

Deploy the gateway as a Docker Compose resource behind Traefik.

> [!NOTE]
> `docker-compose.yml` and the examples use the placeholder domain `mcp.example.com`. Replace the placeholder with your own domain everywhere. The compose file keeps the placeholder on purpose.

## Before you start

- A server running Coolify with Traefik and Let's Encrypt (`certresolver=letsencrypt`).
- A running Hindsight MCP server on a Docker network, and its tenant API key.
- In the examples, `<hindsight-container-name>` stands for the container name of your Hindsight server and `<hindsight-network>` for its Docker network.

## Steps

1. **DNS.** Create an A or AAAA record for the domain (for example `mcp.example.com`) that points to the server IP.
2. **Compose.** Create a Docker Compose resource from this repository. Replace `mcp.example.com` in the Traefik labels with your domain and leave the Coolify domain field empty. The network `coolify` must exist (external). The compose file also lists your Hindsight network under its literal example name `gerbang-net`. Replace that name with the name of your own Hindsight network (`<hindsight-network>`), and adjust the default host in `UPSTREAM_MCP_URL` if your Hindsight install differs. Point `UPSTREAM_MCP_URL` at `http://<hindsight-container-name>:8888/mcp/`.
3. **Volume.** The host folder for `./state` must belong to uid 1000.

   ```bash
   chown 1000:1000 <state-folder>
   ```

   The volume target is the literal `/state` because Coolify rejects variables there.

   > [!WARNING]
   > Do not replace `/state` in `./state:/state` with a variable. Coolify rejects variables in the container path of a volume definition.

4. **Owner password hash.** Generate the hash. The command asks for the password (it is not echoed) twice and requires at least 12 characters. It prints `scrypt:32768:8:1:<salt>:<hash>`.

   ```bash
   python -m gateway.hashpw
   ```

   Copy the output into `OWNER_PASSWORD_HASH`. The format uses colons, so it is safe in `.env` and compose. If another value of yours contains `$`, write `$$` in compose.

5. **Environment.** Fill in the 4 required variables. Create `SESSION_SECRET` with `openssl rand -base64 48` and a static key with `openssl rand -hex 24`. See the [configuration reference](../reference/configuration.md).
6. **Traefik and SSE.** Make sure Traefik does not buffer `text/event-stream` responses and that the idle timeout is long enough. SSE buffering has not been verified on a real Traefik, see [Unverified items](../explanation/unverified.md).
7. **Verify.** Run the smoke script against the public URL.

   ```bash
   PUBLIC_BASE_URL=https://mcp.example.com scripts/smoke.sh
   ```

   The script prints the `/health` response, the `401` challenge for `POST /mcp` without a token, both metadata documents, and a test DCR registration. Set `STATIC_KEY` to also run `tools/list` with a static key.

## Optional: LMS tools through the drive upstream

Skip this section to keep the gateway exactly as it is. Deploy in this order:

1. **Deploy gerbang-drive first.** Set its own variables (table below) and a `MCP_ALLOWED_HOSTS` that includes the internal host name (see the warning below).
2. **Set `DRIVE_UPSTREAM_*` in the gateway and redeploy it.** The gateway refuses to start when the URL or token is missing.
3. **Refresh or reconnect the connector** in ChatGPT or Claude, because clients cache the tool list (see [connect clients](connect-clients.md#lms-tools)).
4. **Run the manual end-to-end checklist** in [connect clients](connect-clients.md#manual-end-to-end-check).

### Environment

Gateway (stage 1, snapshot tools; all other variables have working defaults, see the [configuration reference](../reference/configuration.md#drive-upstream-and-lms-tools)):

| Variable | Value |
|---|---|
| `DRIVE_UPSTREAM_ENABLED` | `true` |
| `DRIVE_UPSTREAM_MCP_URL` | `http://drive-mcp:8000/mcp` (internal name, see below) |
| `DRIVE_UPSTREAM_TOKEN` | Drive's `DRIVE_MCP_TOKEN` |

Stage 2 (live tools) needs two more things:

| Where | Variable | Value |
|---|---|---|
| Drive | `LMS_LIVE_ENABLED` | `true` |
| Drive | `LMS_WS_TOKEN` | Moodle web service token of the user. Stays on Drive, never on the gateway. |
| Drive | `LMS_BASE_URL` | Optional, default `https://lms.example.ac.id` |
| Drive | `LMS_GRADES_ENABLED` | Optional, default `false`. `lms_nilai` exists only when `true`. |
| Gateway | `LMS_TOOL_ALLOWLIST` | `lms_jadwal,lms_tugas,lms_cari_materi,lms_status,lms_tugas_detail,lms_baca_materi,lms_materi_baru,lms_pengumuman,lms_quiz` (add `lms_nilai` only if you want grades) |

The gateway default allowlist stays the 4 snapshot tools. The six live tool names are already in `LMS_TOOL_LIVE` by default, so they use the 10 per minute live bucket and `openWorldHint: true` once you add them to the allowlist. A tool that Drive offers but the allowlist does not name is never listed or forwarded.

**Internal URL.** Both services join the shared Docker network (`gerbang-net`), so the gateway reaches Drive by its compose service name: `DRIVE_UPSTREAM_MCP_URL=http://drive-mcp:8000/mcp`. Coolify may add a suffix to the name of a Compose service container (similar to the Hindsight container name `hindsight-<id>`). To find the real name, run `docker ps --format '{{.Names}}'` on the server, or open a shell in the gateway container and run `getent hosts drive-mcp`. Use the name that resolves. Never use the public domain here, and never put the URL or token in a client.

> [!WARNING]
> gerbang-drive has DNS rebinding protection. It answers **HTTP 421** for any `Host` header that is not in its `MCP_ALLOWED_HOSTS`. The default list is only `drive-mcp.example.com,localhost,127.0.0.1`, so the gateway's request to `http://drive-mcp:8000/mcp` is rejected and the LMS tools never appear. Add the internal host name (without port, Drive allows any port for it) to Drive's variable, for example `MCP_ALLOWED_HOSTS=drive-mcp.example.com,localhost,127.0.0.1,drive-mcp`, and redeploy Drive. Keep the public name in the list. `tools/e2e_local.py` checks this behavior against the real Drive app (see [development](../getting-started/development.md)).

Verify after both are deployed: the gateway logs no `drive upstream answered status 421` warning, and `tools/list` from a client shows the LMS tools (allow up to `DRIVE_LIST_CACHE_TTL` seconds). If the LMS tools are missing, see [Troubleshooting](../operations/troubleshooting.md#lms-tools-are-missing).

## Network and compose facts

- The container exposes port `8000`. Traefik routes to it with `traefik.http.services.gerbang-gateway.loadbalancer.server.port=8000`.
- Hardening in compose: `user: "1000:1000"`, `read_only: true`, a 16 MB `tmpfs` on `/tmp`, `cap_drop: ALL`, `no-new-privileges:true`, `mem_limit: 128m`.
- `TRUST_PROXY` defaults to `true` in compose because Traefik is in front. The code default is `false`.

Next: [connect clients](connect-clients.md). If something fails, see [Troubleshooting](../operations/troubleshooting.md).
