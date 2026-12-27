# Telegram bot

The bot is optional (compose profile `bot`). It captures notes, voice notes, photos and links into your drive folder, answers questions from Hindsight, and sends reminders. It polls Telegram, so it needs no public URL. Run exactly one instance: a second poller causes Telegram `409 Conflict`.

## 1. Create the bot

1. In Telegram, open [@BotFather](https://t.me/BotFather) and send `/newbot`. Pick a name and a username that ends in `bot`.
2. Copy the token into `.env` as `TELEGRAM_BOT_TOKEN`.
3. Find your numeric user ID (send any message to [@userinfobot](https://t.me/userinfobot)) and set `TELEGRAM_ALLOWED_USER_ID`. This is a number, not your `@username`. Messages from anyone else are dropped.

## 2. Start

```bash
docker compose --profile bot up -d --build
docker compose logs -f bot
```

Send `/start` to your bot. `/status` shows capture counts and service health. Without any AI provider the bot runs capture-only: free text becomes a note.

## 3. Turn on the assistant (optional)

Set one OpenAI-compatible provider in `.env`:

```bash
LLM_BASE_URL=https://api.example.com/v1
LLM_API_KEY=<key>
LLM_MODEL=<model name>
```

Presets for other providers (`NVIDIA_*`, `GEMINI_*`, `GROQ_*`, `DEEPSEEK_*`, OpenRouter) and their order (`AGENT_PROVIDER_ORDER`) are in `.env.example` section 6. `AI_ENABLED=true` makes the bot refuse to start when no provider is complete, which is useful to catch typos.

## Where its data goes

The bot mounts the same `drive-data` volume as the drive service at `/data/drive`:

| Folder | Content |
|---|---|
| `notes/` | Captured notes (Markdown), ingested into the `notes` bank when the drive profile runs |
| `courses/_lms/` | Schedule and assignment documents synced from Moodle (`LMS_ENABLED=true`) |
| `courses/_materi/` | Downloaded course files (`LMS_MATERI_DOWNLOAD_ENABLED=true`) |

Its own database (`bot.db`, `lms.db`) is in the `bot-state` volume at `/state`.

## Use it with the drive service

```bash
MCP_SERVER_URL=http://drive:8000/mcp        # Drive tools for the agent
DRIVE_MCP_BASE_URL=http://drive:8000        # uploads and previews
DRIVE_MCP_HEALTH_URL=http://drive:8000/health
BRIDGE_DB_PATH=/data/drive-state/bridge.db  # ingest status in /status
```

`DRIVE_MCP_TOKEN` is shared automatically. Add `drive` to `MCP_ALLOWED_HOSTS` if you changed that variable. The bot works without the drive service: Drive tools are simply absent.

## Commands

See [Commands](../services/bot/docs/reference/commands.md) and [Features](../services/bot/docs/reference/features.md). Language: `GERBANG_LANG=en|id`. Time zone: `GERBANG_TIMEZONE`.

## Health check

The bot has no HTTP port. The compose health check passes when the container runs and `bot.db` opens. It does not prove that Telegram is reachable. Use `/status` for that.

Not verified: a live start against the real Telegram API (needs a real token).
