# Deployment on Coolify

This is the full procedure. The short version is in the [README](../../README.md#deploy-to-coolify). Host preparation is in [Host preparation](host-preparation.md). Post-deploy checks are in [Release checklists](../operations/release-checklists.md).

Host paths in this repo contain a Coolify service UUID. It is written `<service-uuid>` in these docs. Use the real value from your Coolify service folder.

1. Complete the host preparation above.
2. Create a new Docker Compose resource from `AnggaPuspa/gerbang`.
3. Set the environment variables from `.env.example` in Coolify (at least the required ones, plus `DRIVE_MCP_STATE_HOST_PATH` and `DRIVE_MCP_HEALTH_URL`). For bankless `/ask`, set `HINDSIGHT_READ_BANKS=auto` or leave it unset. The old value `notes,courses` still works as an allowlist, but `/ask siapa saya` needs `personal` to be readable.
4. Confirm the external networks `<hindsight-network>` and `coolify` exist (`docker network ls`).
5. Deploy. Run exactly one instance, because a second poller causes Telegram `409 Conflict`.
6. Send `/status` to the bot to confirm it works.

The compose file declares no `ports:`, Traefik labels or domain. The container runs as `1000:1000`, with a read-only root filesystem, `cap_drop: [ALL]`, `no-new-privileges` and a 150 MB memory limit.

> [!NOTE]
> Coolify rejects variables in the container path of a volume definition. `docker-compose.yml` uses variables only on the host side (`${DRIVE_MCP_STATE_HOST_PATH:-...}`, `${DRIVE_HOST_PATH:-...}`, `${LMS_MATERI_HOST_PATH:-...}`, `${LMS_DOCS_HOST_PATH:-...}`). Container paths are literal. The compose file reads `.env` through `env_file`.
