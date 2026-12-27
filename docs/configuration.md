# Configuration

Every setting is an environment variable. One root file, [`.env.example`](../.env.example), lists all of them in sections, each with a one line explanation. Copy it to `.env`. `docker-compose.yml` passes each variable to the services that read it. Empty or unset means "use the default of the service".

On Coolify, enter the variables in the UI instead of using a file ([Coolify guide](../deploy/coolify.md)).

## Required values

| Variable | Service | Purpose | Generate |
|---|---|---|---|
| `HINDSIGHT_API_LLM_API_KEY` | hindsight | API key of the LLM provider | from your provider |
| `HINDSIGHT_API_TENANT_API_KEY` | hindsight, gateway, drive, bot | Shared secret. Hindsight rejects requests without it. | `openssl rand -hex 32` |
| `PUBLIC_BASE_URL` | gateway | Public URL of the gateway, https (http only for localhost) | your domain |
| `OWNER_PASSWORD_HASH` | gateway | scrypt hash of the owner password | `python3 -m gateway.hashpw` in `services/gateway` |
| `SESSION_SECRET` | gateway | Signs login session cookies (32 or more characters) | `openssl rand -hex 32` |
| `DRIVE_MCP_TOKEN` | drive profile | Bearer token of the drive service (24 or more characters) | `openssl rand -hex 32` |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_ID` | bot profile | From BotFather and your numeric Telegram ID | [Telegram bot](telegram-bot.md) |

There are no default passwords or tokens. `hindsight` and `gateway` stop at `docker compose up` with a message when a required value is missing. The drive and bot services sit behind profiles. Compose reads every service definition even when its profile is off, so their secrets are checked by the application when it starts (it exits and names the variable).

## Where each variable is explained

| Service | What it covers | Detailed reference |
|---|---|---|
| Hindsight | Image tag, LLM provider, model, base URL, memory limit, UI port | `.env.example` section 2, [Hindsight configuration docs](https://hindsight.ai/oss/developer/configuration) |
| Shared | Time zone, language, bank names, log level, LMS switches | `.env.example` section 3, [i18n](i18n.md) |
| Gateway | Static keys, tool policy, OAuth lifetimes, drive and LMS upstream | `.env.example` section 4, [gateway reference](../services/gateway/docs/reference/configuration.md) |
| Drive | Ingest, write mode, uploads, previews, live LMS tools | `.env.example` section 5, [drive reference](../services/drive/docs/reference/configuration.md) |
| Bot | Telegram, AI providers, capture, routines, LMS, media | `.env.example` section 6, [bot reference](../services/bot/docs/reference/configuration.md) |
| Deployment | Image tag, host ports, reverse proxy example | `.env.example` section 7 |

## Hindsight

The compose file uses the official image and pins a version (`HINDSIGHT_VERSION=1.4.1`). It sets `HINDSIGHT_API_TENANT_EXTENSION` so the API key is enforced, and passes `HINDSIGHT_API_LLM_PROVIDER`, `HINDSIGHT_API_LLM_API_KEY`, and, when set, `HINDSIGHT_API_LLM_MODEL` and `HINDSIGHT_API_LLM_BASE_URL`. Any other Hindsight setting can be added to the `environment:` list of the `hindsight` service in a compose override file. Data lives in the `hindsight-data` volume at `/home/hindsight/.pg0` (embedded Postgres). For an external Postgres, follow the Hindsight documentation and add `HINDSIGHT_API_DATABASE_URL` through an override.

## Safe defaults worth knowing

| Setting | Default | Meaning |
|---|---|---|
| `TOOL_ALLOWLIST` | `list_banks,recall,reflect` | Clients can read, not write. Add `retain` to allow writes. |
| `DRIVE_WRITE_ENABLED` | `false` | The drive write tools are not even registered. |
| `LMS_ENABLED` | `false` | No Moodle access anywhere. |
| `LMS_GRADES_ENABLED`, `LMS_SUBMIT_ENABLED` | `false` | Grades and assignment submission have their own switches. |
| `GERBANG_TIMEZONE` | `UTC` | Schedules and displayed times. |
| `GERBANG_LANG` | `en` | `id` switches messages and prompts to Indonesian. |
| Published ports | `127.0.0.1` only | The gateway, drive and Hindsight UI are not reachable from other machines unless you change it. |

## Container paths

These are fixed in `docker-compose.yml` and are not variables: `/state` (gateway, drive, bot), `/drive` (drive), `/data/drive` and `/data/drive-state` (bot), `/home/hindsight/.pg0` (Hindsight). Coolify rejects variables in the container side of a volume, so they stay literal.

## Check your file

`python scripts/check_compose.py` validates `docker-compose.yml`. The tests in `tests/` check that every variable the code reads is listed in `.env.example` and reaches its container.
