# Gerbang documentation

| Page | What it covers |
|---|---|
| [Getting started](getting-started.md) | Run everything with Docker Compose in five minutes |
| [Configuration](configuration.md) | Required values, safe defaults, where each variable is explained |
| [Connect clients](connect-clients.md) | ChatGPT, Claude, Cursor and Kiro, Gemini CLI |
| [Architecture](architecture.md) | Services, data flow, trust boundaries (diagram) |
| [Security model](security.md) | What is protected by default and what you must do |
| [LMS (Moodle)](lms-moodle.md) | Optional Moodle integration and how to get a token |
| [Telegram bot](telegram-bot.md) | Create and run the bot |
| [Backup and restore](backup-restore.md) | Volumes and how to copy them |
| [Troubleshooting](troubleshooting.md) | Common problems and fixes |
| [Internationalization](i18n.md) | English and Indonesian support |
| [Roadmap](ROADMAP.md) | Planned work |

## Deployment

- [Docker Compose](getting-started.md) (the root `docker-compose.yml`)
- [Coolify](../deploy/coolify.md)
- [Traefik example](../deploy/compose.traefik.example.yml)

## Per-service documentation

- [Gateway](../services/gateway/docs/README.md)
- [Drive](../services/drive/docs/README.md)
- [Bot](../services/bot/docs/README.md)

## Project

[Research notes and sources](project/research.md)
