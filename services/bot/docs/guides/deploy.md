# Deploy the bot

The bot is the `bot` service of the root `docker-compose.yml`, behind the compose profile `bot`. Create the Telegram bot first: [Telegram bot](../../../../docs/telegram-bot.md) and [Telegram setup](../getting-started/telegram-setup.md).

```bash
docker compose --profile bot up -d --build
docker compose logs -f bot
```

Run exactly one instance. A second poller on the same token causes Telegram `409 Conflict`.

## Required values

`TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USER_ID`. The service exits at start without them. Hindsight access (`HINDSIGHT_API_BASE_URL`, the tenant key) is filled by compose. Without an AI provider the bot runs capture-only.

## Volumes

| Volume | Container path | Purpose |
|---|---|---|
| `drive-data` | `/data/drive` | The same folder as the drive service. The bot writes `notes/`, `courses/_lms/` and `courses/_materi/` into it (`NOTES_DIR`, `LMS_DOCS_DIR`, `LMS_MATERI_DIR` are fixed by compose) and reads files it sends to Telegram (`DRIVE_ROOT_DIR`). |
| `bot-state` | `/state` | `bot.db`, `lms.db` |
| `drive-state` | `/data/drive-state` (read-only) | `bridge.db` of the drive service, for ingest status. Set `BRIDGE_DB_PATH=/data/drive-state/bridge.db`. |

The volumes are created owned by uid 1000, which is the user of the container. To use your own host folder instead of `drive-data`, use an override file as described in [Deploy the drive service](../../../drive/docs/guides/deploy.md#the-folder).

## With or without the drive service

Without the drive profile the bot still saves notes (they sit in the volume until the drive service starts and ingests them) and has no Drive tools. To use Drive tools set `MCP_SERVER_URL=http://drive:8000/mcp`, `DRIVE_MCP_BASE_URL=http://drive:8000` and `DRIVE_MCP_HEALTH_URL=http://drive:8000/health`.

## Verify

Send `/status` to the bot, then run the [release checklists](../operations/release-checklists.md). The compose health check only proves that the process runs and `bot.db` opens.
