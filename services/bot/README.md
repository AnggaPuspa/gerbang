# gerbang-bot

A self-hosted Telegram bot that captures notes into your Drive and answers questions from your Hindsight memory.

> [!WARNING]
> Do not send secrets (passwords, API keys, tokens) to the bot. Captured messages are stored raw as Markdown, with no content inspection, and are then ingested into your memory. The bot never asks for secrets in chat.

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

**You are here:** `gerbang-bot` - the Telegram front end that captures notes and answers from memory.

## How it works

The bot is single-user and uses Telegram long polling, so it needs no domain, reverse proxy or open port. Only `TELEGRAM_ALLOWED_USER_ID` can use it.

```mermaid
flowchart LR
    TG[Telegram] <-->|long polling| BOT[gerbang-bot]
    BOT -->|writes notes| NOTES[(notes/)]
    BOT -->|reads, read-only| BRIDGE[(bridge.db)]
    BOT --> DB[(state/bot.db)]
    BOT -->|"/ask, agent tools"| HS[(Hindsight)]
    BOT -->|"/upload, MCP tools, preview links"| DMCP[gerbang-drive]
    BOT -->|chat, vision, speech| AI["OpenRouter, NVIDIA NIM, Gemini, Groq, DeepSeek, Mistral"]
    BOT -->|read-only API| LMS[Moodle LMS]
```

## Features

- Quick capture of text, links, voice notes and photos into `notes/YYYY/<slug>.md`.
- `/ask` answers from Hindsight banks, with direct follow-up questions.
- Study loop with `/refresher`, `/quiz` and `/jawab`, and scheduled routines with `/routine`.
- Moodle LMS (read-only): schedule, assignments, materials and deadline reminders.
- Interactive Telegram menu with buttons that edit the same message.
- Optional personal agent with tools for memory, LMS, notes, routines and Drive files.
- Photo and document upload to Drive with clean names, and a "Buka" preview button.

The full list is in [Features](docs/reference/features.md).

## Prerequisites

- Docker with Compose (any Linux server, or Coolify)
- Telegram bot token and your numeric Telegram user ID (see [Telegram setup](docs/getting-started/telegram-setup.md))
- OpenRouter API key(s) and model list (for AI features)
- Optional, for the personal agent: an API key for NVIDIA NIM, Gemini or Groq (see [Personal agent](docs/explanation/personal-agent.md))
- Hindsight API URL and tenant API key
- A running gerbang-drive (the bot reads its `bridge.db` and health endpoint)
- `python-telegram-bot>=22.7,<23` (pinned in `requirements.txt`). Button colors need 22.7 or newer
- Python 3.12 for local development (the Dockerfile uses `python:3.12-slim`)

## Quick start (local)

1. Create the bot with [@BotFather](https://t.me/BotFather): send `/newbot`, choose a name and a username that ends in `bot`, and copy the token.
2. Send any message to [@userinfobot](https://t.me/userinfobot) to get your numeric user ID. This is the ID, not your `@username`.
3. Create a virtual environment and install the dependencies:

   ```bash
   python -m venv .venv
   # Linux/macOS: source .venv/bin/activate
   # Windows PowerShell: .venv\Scripts\Activate.ps1
   pip install -r requirements.txt -r requirements-dev.txt
   ```

4. Copy `.env.example` to `.env`. Set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_ID`, `HINDSIGHT_API_BASE_URL` and `HINDSIGHT_API_TENANT_API_KEY`. Point the paths at local folders, for example `NOTES_DIR=./tmp/notes`, `BRIDGE_DB_PATH=./tmp/bridge.db` and `STATE_DB_PATH=./tmp/bot.db`.
5. Run the bot:

   ```bash
   python -m app.main
   ```

6. Run the tests:

   ```bash
   pytest
   ```

> [!WARNING]
> Use a separate test bot token. Two processes polling the same token cause `409 Conflict`.

More in [Local development](docs/getting-started/development.md).

## Configuration

Copy `.env.example` to `.env` and fill in values. A missing or invalid required variable makes the bot exit at startup with a log line naming the variable. The value is never printed.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes | none | Bot token from @BotFather |
| `TELEGRAM_ALLOWED_USER_ID` | yes | none | Your numeric Telegram user ID |
| `HINDSIGHT_API_BASE_URL` | yes | Hindsight container hostname set in config/compose | Hindsight API |
| `HINDSIGHT_API_TENANT_API_KEY` | yes | none | Hindsight bearer token |
| `OPENROUTER_API_KEYS` | for AI | none | Comma-separated keys, rotated round-robin |
| `OPENROUTER_MODELS` | for AI | none | Ordered model fallback chain |
| `DRIVE_MCP_HEALTH_URL` | no | empty | gerbang-drive health URL, `http://drive:8000/health` with the compose file |
| `BRIDGE_DB_PATH` | no | empty | Container path of the drive `bridge.db`, `/data/drive-state/bridge.db` with the compose file |
| `NVIDIA_API_KEY` | no | none | Enables the personal agent (NVIDIA NIM). Gemini or Groq also need a model |
| `MCP_SERVER_URL` | no | empty | MCP endpoint of gerbang-drive. Empty disables MCP tools |
| `LMS_WS_TOKEN` | no | none | Moodle web-service token. Empty disables LMS |

All variables, with defaults and ranges, are in the [configuration reference](docs/reference/configuration.md).

## Deploy

The bot is part of the root `docker-compose.yml` under the compose profile `bot`. It has no port or domain because it polls Telegram. Run exactly one instance: a second poller causes Telegram `409 Conflict`. Follow [Telegram bot](../../docs/telegram-bot.md) and [Deploy the bot](docs/guides/deploy.md).

```bash
docker compose --profile bot up -d --build
```

Then send `/status` to the bot and run the [release checklists](docs/operations/release-checklists.md). Not verified: a live start of the bot, because it needs a real Telegram token.

## Usage

Send text, a link, a voice note or a photo and the bot saves it as a note. The main commands:

| Command | What it does |
|---|---|
| `/ask <question>` | Answers from Hindsight. Reply to the answer to follow up, `/selesai` to end |
| `/catat <isi>` | Saves `<isi>` as a note, even during a conversation |
| `/last`, `/undo` | Lists the 5 latest captures, deletes the latest one |
| `/routine` | Lists and manages scheduled routines |
| `/matkul`, `/refresher`, `/quiz`, `/jawab` | Course picker and study loop |
| `/jadwal`, `/tugas`, `/materi`, `/lms` | LMS schedule, assignments, materials and sync |
| `/start`, `/menu`, `/help` | Opens the interactive home card |
| `/status`, `/model` | Service health, counts and model chain |

All commands and message routes are in [Commands](docs/reference/commands.md) and [Message routing](docs/explanation/message-routing.md).

## Troubleshooting

Details and more items are in [Troubleshooting](docs/operations/troubleshooting.md).

| Symptom | Cause | Fix |
|---|---|---|
| Telegram `409 Conflict` | Two processes poll the same token | Run exactly one instance. Use a separate token for local runs |
| `⚠️ Gagal menyimpan catatan` | `notes/` is not writable by uid/gid 1000 | `chown -R 1000:1000` on `notes` |
| Bot cannot write `bot.db` | `./state` is not owned by uid/gid 1000 | `chown -R 1000:1000 ./state` |
| Monitor reports `bridge.db` unreadable | `BRIDGE_DB_PATH` is empty or wrong, or the drive service is not running | Start the drive profile and set `BRIDGE_DB_PATH=/data/drive-state/bridge.db` |
| Health check of gerbang-drive fails | Container name differs (random suffix) | Set `DRIVE_MCP_HEALTH_URL` from `docker ps` names |
| Bot exits at startup naming a variable | Missing or invalid value | Fix the variable named in the log |
| `AI belum dikonfigurasi.` | `OPENROUTER_API_KEYS` or `OPENROUTER_MODELS` is empty | Set both |
| LMS folders root-owned | Docker created the missing mount source | Create and `chown 1000:1000` the `_lms` and `_materi` folders first |
| "Buka" button missing | gerbang-drive has no preview, or it is off | Deploy the preview feature, check `PREVIEW_BUTTON_ENABLED` |

## Documentation

- [docs/README.md](docs/README.md): index of all documents.
- [System overview](docs/system-overview.md): how the three services fit together.
- [Getting started](docs/getting-started/development.md): local development and [Telegram setup](docs/getting-started/telegram-setup.md).
- [Guides](docs/guides/deploy.md): deploy the bot with the root compose file.
- [Configuration](docs/reference/configuration.md), [commands](docs/reference/commands.md) and [features](docs/reference/features.md).
- [Explanation](docs/README.md#explanation): routing, media worker, uploads, LMS, routines, personal agent.
- [Release checklists](docs/operations/release-checklists.md): manual checks after deploy.
- [Troubleshooting](docs/operations/troubleshooting.md): symptoms, causes and fixes.
- [Migration map](docs/readme-migration-map.md): where each section of the old README went.

## Security notes

- Only `TELEGRAM_ALLOWED_USER_ID` can use the bot. All other updates are dropped silently.
- Only `notes` is mounted writable, plus the `_lms` (and opt-in `_materi`) folders. `bridge.db` is read-only. The whole Drive is mounted read-only so the agent can send files.
- Keys and tokens are never logged.
- `/ask` only reads Hindsight. The agent has one write tool, `memory_retain`, which appends an item and never replaces a document.

Full list: [Security notes](docs/explanation/security-notes.md).

## License

No license file is present in this repository.
