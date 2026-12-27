# Deploy the drive service

The drive service is the `drive` service of the root `docker-compose.yml`, behind the compose profile `drive`. General steps: [Getting started](../../../../docs/getting-started.md), [Deploy on Coolify](../../../../deploy/coolify.md). This page covers what is specific to the drive service.

```bash
docker compose --profile drive up -d --build
```

## Required value

`DRIVE_MCP_TOKEN` (24 or more characters, `openssl rand -hex 32`). The service exits at start without it. Without `HINDSIGHT_API_TENANT_API_KEY` the MCP server still runs but does not ingest. Compose passes that key from the same variable as Hindsight.

## The folder

Drive is a plain folder. There is no Google Drive integration. By default the folder is the named volume `drive-data`, mounted at `/drive`, and shared with the bot (at `/data/drive`). To fill it:

- **Use your own host folder.** Add a `docker-compose.override.yml` next to the compose file:

  ```yaml
  services:
    drive:
      volumes:
        - /srv/my-notes:/drive
  ```

  The folder must be owned by uid 1000 (`sudo chown -R 1000:1000 /srv/my-notes`). If the bot runs too, give it the same folder in the override.
- **Sync tools.** Mount the same folder into FileBrowser, Syncthing or similar so that your files appear in it.
- **Copy once.** `docker cp ./notes/. $(docker compose ps -q drive):/drive/notes/`, then `docker compose exec drive ls /drive`. The files must be readable by uid 1000.

Top-level folder names decide the Hindsight bank: `notes/` goes to the `notes` bank, `courses/_lms/` to `courses`, `projects/<bank>/` to `<bank>` when you list it in `INGEST_PROJECT_BANKS`. The `profile` bank is never ingested. See [Auto-ingest](../reference/auto-ingest.md).

## Volumes

| Volume | Container path | Purpose |
|---|---|---|
| `drive-data` | `/drive` | The folder. Mounted read-write; without `DRIVE_WRITE_ENABLED=true` the write tools do not exist. |
| `drive-state` | `/state` | `bridge.db` (ingest bookkeeping) |

For a hard read-only mount in your override use `/srv/my-notes:/drive:ro`.

## Allowed hosts and preview links

`MCP_ALLOWED_HOSTS` defaults to `drive,localhost,127.0.0.1`. Add your public host name when you publish preview links through a proxy, and set `DRIVE_PUBLIC_BASE_URL` to that https URL (compose passes it as `PUBLIC_BASE_URL`). The `/p/` preview routes need no extra proxy rule when the proxy forwards the whole host.

## Verify

```bash
curl -s http://localhost:8001/health                                          # {"status":"ok"}
curl -s -o /dev/null -w "%{http_code}\n" -X POST http://localhost:8001/mcp    # 401
```

Then continue with [Enable write mode](enable-write-mode.md) if you want writes and uploads, and [Connect MCP clients](connect-clients.md).
