# Deploy to Coolify

Deploy the server as a Docker Compose resource behind Traefik.

> [!NOTE]
> `docker-compose.yml` and the examples use `drive-mcp.example.com`. Replace it with your own domain in the Traefik labels, `MCP_ALLOWED_HOSTS` and `PUBLIC_BASE_URL`.

## Before you start

- A server running Coolify with Traefik and Let's Encrypt (`certresolver=letsencrypt`).
- A running Hindsight server on a Docker network, and its tenant API key.
- A FileBrowser Quantum data folder on the host that is owned by uid 1000.
- In the examples, `<hindsight-container-name>` stands for the container name of your Hindsight server and `<hindsight-network>` for its Docker network. The compose file lists them as literals (hostname and network name). Edit them to match yours.

## Steps

1. **DNS.** Add an A record `drive-mcp.example.com` that points to `203.0.113.10`. For your own deployment, use your domain and your server IP.
2. **Resource type.** Create a Docker Compose resource from this repository (file `docker-compose.yml`). Leave the domain field empty, because routing is set by the Traefik labels in the compose file.
3. **Environment.** Fill in the environment variables `DRIVE_MCP_TOKEN` and `HINDSIGHT_API_TENANT_API_KEY`. Do not set `DRIVE_WRITE_ENABLED` yet: its default is `false` (the write tools are not registered). For write mode, see [Enable write mode](enable-write-mode.md). The full list is in the [configuration reference](../reference/configuration.md).
4. **Host folders and permissions.** The state folder must be writable by uid 1000, and so must the Drive data folder. After the first deploy, run on the VPS (adjust to the resource folder in Coolify):

   ```bash
   cd /data/coolify/applications/<uuid-resource>   # the folder where ./state is created
   mkdir -p state && sudo chown -R 1000:1000 state
   ```

   Then redeploy. If you skip this, the log contains the message `Cannot open the state database ...`.
5. **Networks.** The compose file attaches the container to two external networks: `coolify` and `<hindsight-network>`. Both must exist. Check the network name of your Hindsight install and edit the compose file if it differs. Also check the default host in `HINDSIGHT_API_URL` (`http://<hindsight-container-name>:8888`).
6. **Domain and Traefik.** The labels in the compose file route `Host(...)` on HTTP (redirected to HTTPS) and HTTPS with `certresolver=letsencrypt` to port `8000`. The `Host(...)` rule covers the whole host, so `/p/` (file preview) is routed with no extra label. Change the host in the labels, `MCP_ALLOWED_HOSTS` and `PUBLIC_BASE_URL` if you use another domain.
7. **Verify.** Run these checks:

   ```bash
   curl -s https://drive-mcp.example.com/health        # {"status":"ok"}
   curl -s -o /dev/null -w "%{http_code}\n" -X POST https://drive-mcp.example.com/mcp   # 401
   ```

## Volumes

The compose file mounts two volumes:

- `/data/coolify/services/<service-uuid>/data:/drive:rw`. The real compose file contains a Coolify service UUID. This documentation writes it as `<service-uuid>`. Use the data folder of your own FileBrowser.
- `./state:/state`.

> [!WARNING]
> Coolify rejects variables in the container path of a volume definition, so the compose file uses literals there (`/drive:rw`, `/state`). Do not replace them with variables. `DRIVE_MOUNT_MODE` is only used by `docker-compose.local.yml`.

The `/drive` mount is `:rw` on purpose. While `DRIVE_WRITE_ENABLED=false`, write protection is in the application layer (the write tools are not registered and `/upload` answers 403), not in the mount. For a hard read-only mount, change `:rw` to `:ro` on the `/drive` volume line in `docker-compose.yml`.

## Live LMS tools and the gateway

Deploy this server **before** the gateway (`gerbang-gateway`), because the gateway lists and calls the live LMS tools here. To turn the tools on, set these variables in the Coolify environment (the compose file passes them through):

- `LMS_LIVE_ENABLED=true` and `LMS_WS_TOKEN=<moodle web service token>`. Both are needed. Keep the token only in the Coolify environment.
- Optional: `LMS_BASE_URL`, `LMS_GRADES_ENABLED`, `LMS_LIVE_MAX_ATTACH`, `LMS_LIVE_MAX_MB`, `LMS_LIVE_TEXT_MAX_CHARS`, `LMS_LIVE_TIMEOUT_SECONDS`, `LMS_LIVE_CONCURRENCY`. Defaults and meaning are in the [configuration reference](../reference/configuration.md#live-lms-tools).
- `MCP_ALLOWED_HOSTS`: add the internal service name, for example `drive-mcp.example.com,drive-mcp,localhost,127.0.0.1`. The gateway reaches this server as `drive-mcp:8000`. Without the internal name the Host check answers **HTTP 421** and every gateway call fails.
- On the gateway, set `DRIVE_UPSTREAM_TOKEN` to the same value as this server's `DRIVE_MCP_TOKEN`. The gateway sends it as a Bearer token.

The gateway container must share a Docker network with this one. The container needs no extra volume or disk write for the live tools: downloads stay in memory, so the read-only root filesystem and the 16 MB `/tmp` are unaffected.

## Hardening already in compose

The production compose file sets `mem_limit: 200m`, `read_only: true` (the container root filesystem; the Drive and `/state` stay writable), `cap_drop: ALL`, `no-new-privileges`, user `1000:1000`, the Drive mounted `:rw` as a literal (writing is still guarded by `DRIVE_WRITE_ENABLED`), and the external networks `coolify` and `<hindsight-network>`.

Next: [connect clients](connect-clients.md). If something fails, see [Troubleshooting](../operations/troubleshooting.md).
