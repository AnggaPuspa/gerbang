# Gerbang

One MCP gateway that connects any AI client to your memory ([Hindsight](https://github.com/vectorize-io/hindsight)), your files, and your LMS. Self-hosted, read-only by default.

[![CI](https://github.com/AnggaPuspa/gerbang/actions/workflows/ci.yml/badge.svg)](https://github.com/AnggaPuspa/gerbang/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

![Gateway sign-in page](docs/images/gateway-login.png)

## What it is and why

AI clients such as ChatGPT, Claude, Cursor and Kiro can speak MCP, but a memory server should not face the internet without authentication. Gerbang puts an OAuth 2.1 gateway in front of Hindsight, adds a plain-folder file service and an optional Telegram capture bot, and starts the whole stack with one `docker compose up`.

- You own the data. Everything runs on your machine or server.
- Clients get the least access that works: only `list_banks`, `recall` and `reflect` unless you allow more.
- Every part beyond memory and the gateway is optional: Drive, the Telegram bot, Moodle (LMS).

## Architecture

```mermaid
flowchart LR
    AI["AI clients<br/>ChatGPT, Claude, Cursor, Kiro"] -->|"OAuth 2.1 or static key"| GW[gateway]
    GW -->|"MCP, tenant key"| HS[(Hindsight)]
    TG[Telegram] <--> BOT["bot (optional)"]
    BOT -->|"recall, retain"| HS
    BOT --- FILES[(Drive folder)]
    DR["drive (optional)"] --- FILES
    DR -->|auto-ingest| HS
    GW -.->|"LMS tools, optional"| DR
    HS --> LLM[LLM provider]
```

Details: [docs/architecture.md](docs/architecture.md).

## Features

- **Gateway** (`services/gateway`): OAuth 2.1 with PKCE, dynamic client registration and client ID metadata documents, rotating refresh tokens, static keys, tool allowlist and denylist, bank write rules, rate limits, one audit line per call.
- **Drive** (`services/drive`): MCP tools over a mounted folder (list, read, search, signed preview links), optional writes and uploads, auto-ingest into Hindsight, optional live Moodle tools. There is no Google Drive integration; any folder works, for example one synced with Syncthing or FileBrowser.
- **Bot** (`services/bot`): Telegram capture of notes, voice and photos, answers from memory, routines and reminders. Starts in capture-only mode without an AI provider and works without Drive.
- **Hardened Compose file**: non-root user, `cap_drop: ALL`, `no-new-privileges`, memory limits, read-only root filesystem, health checks, required secrets that fail fast.
- **English by default, Indonesian on request** (`GERBANG_LANG=en|id`). See [docs/i18n.md](docs/i18n.md) for coverage.

## Quick start (5 minutes)

You need Docker with the Compose plugin, an API key for an LLM provider (Hindsight uses it to extract memories) and about 4 GB of free memory. The full guide is [docs/getting-started.md](docs/getting-started.md).

```bash
git clone https://github.com/AnggaPuspa/gerbang.git
cd gerbang
cp .env.example .env
```

Fill in the five required values in `.env`: `HINDSIGHT_API_LLM_API_KEY`, `HINDSIGHT_API_TENANT_API_KEY` and `SESSION_SECRET` (`openssl rand -hex 32` for the last two), `OWNER_PASSWORD_HASH` and `PUBLIC_BASE_URL` (`http://localhost:8000` for a local test).

```bash
# Prints one line that starts with scrypt: paste it into .env
cd services/gateway && python3 -m gateway.hashpw && cd ../..

docker compose up -d --build
curl -s http://localhost:8000/health            # {"status":"ok"}
```

Add the optional services with profiles:

```bash
docker compose --profile drive up -d                  # Drive (set DRIVE_MCP_TOKEN first)
docker compose --profile drive --profile bot up -d    # Drive and the Telegram bot
```

Then connect a client with the MCP URL `<PUBLIC_BASE_URL>/mcp`: [docs/connect-clients.md](docs/connect-clients.md).

## Configuration

All settings are environment variables in one root [`.env.example`](.env.example). The ones that matter first:

| Variable | Purpose | Default |
|---|---|---|
| `HINDSIGHT_API_LLM_API_KEY`, `HINDSIGHT_API_LLM_PROVIDER` | LLM used by Hindsight | required, `openai` |
| `HINDSIGHT_API_TENANT_API_KEY` | Secret between Hindsight and its clients | required |
| `PUBLIC_BASE_URL`, `OWNER_PASSWORD_HASH`, `SESSION_SECRET` | Gateway login and OAuth | required |
| `TOOL_ALLOWLIST` | Tools clients may call | `list_banks,recall,reflect` |
| `GERBANG_TIMEZONE` | Time zone for times and schedules | `UTC` |
| `GERBANG_LANG` | `en` or `id` | `en` |
| `LMS_ENABLED`, `LMS_BASE_URL` | Optional Moodle integration | `false` |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | OpenAI-compatible model for the bot | unset (capture only) |

Reference: [docs/configuration.md](docs/configuration.md).

## Screenshots

| Sign in | Consent |
|---|---|
| ![Sign-in page](docs/images/gateway-login.png) | ![Consent page](docs/images/gateway-consent.png) |

The screenshots use synthetic data.

## Documentation

[Getting started](docs/getting-started.md), [Configuration](docs/configuration.md), [Connect clients](docs/connect-clients.md), [Architecture](docs/architecture.md), [Security model](docs/security.md), [LMS (Moodle)](docs/lms-moodle.md), [Telegram bot](docs/telegram-bot.md), [Backup and restore](docs/backup-restore.md), [Troubleshooting](docs/troubleshooting.md), [i18n](docs/i18n.md), [Roadmap](docs/ROADMAP.md). Deployment: [Coolify](deploy/coolify.md), [Traefik example](deploy/compose.traefik.example.yml). The full index is [docs/README.md](docs/README.md).

## Status: v0.1.0

This is the first release. What it does not claim:

- **Not run on a real Docker host by the maintainers before release.** The Compose file, the images and the health checks were checked with offline tests and structure checks only. Expect to fix small deployment issues and please report them.
- **Hindsight health check and Coolify profiles** are unverified (see [docs/troubleshooting.md](docs/troubleshooting.md) and [deploy/coolify.md](deploy/coolify.md)).
- **Gemini CLI** connection steps are unverified. The other client guides follow each vendor's public docs and were not re-tested against live accounts for this release.
- **Moodle** support was written against one site's API responses. Other sites may differ.
- **Translations are partial:** about 59% of the bot's user-facing strings, 100% of the gateway's and 81% of the drive service's are in the catalogs. The rest is Indonesian. See [docs/ROADMAP.md](docs/ROADMAP.md).
- **Type checking is a lenient baseline** (see [CONTRIBUTING.md](CONTRIBUTING.md)).

## Built with Kiro

This project is built spec-driven with [Kiro](https://kiro.dev). The requirements, designs and task lists live in [`.kiro/specs/`](.kiro/specs/), one folder per feature, prefixed with the service name. See [.kiro/README.md](.kiro/README.md).

## Security

Report vulnerabilities privately, not in a public issue. See [SECURITY.md](SECURITY.md). The security model is in [docs/security.md](docs/security.md).

## Contributing

Pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE). Third-party notices: [gateway](services/gateway/THIRD_PARTY_NOTICES.md), [drive](services/drive/THIRD_PARTY_NOTICES.md).
