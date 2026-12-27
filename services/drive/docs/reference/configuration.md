# Configuration reference

All settings are read once from environment variables (`app/config.py`). `docker-compose.yml` passes some of them through; see [Compose pass-through](#compose-pass-through) for the ones it does not.

In this document, `<hindsight-container-name>` stands for the container name of your Hindsight server and `<hindsight-network>` for its Docker network. The compose file uses the literal values of an installation.

## Core

| Variable | Default | Purpose |
|---|---|---|
| `DRIVE_MCP_TOKEN` | required | Bearer token for `/mcp`, at least 24 characters |
| `MCP_ALLOWED_HOSTS` | `drive-mcp.example.com,localhost,127.0.0.1` | Host header allowlist (DNS rebinding protection from the SDK). When the gateway calls this server over the Docker network, add the internal service name (for example `drive-mcp`), see [Behind the gateway](#behind-the-gateway) |
| `MCP_ALLOWED_ORIGINS` | empty | Only needed for browser clients |
| `DRIVE_ROOT` / `STATE_DB` | `/drive` / `/state/bridge.db` | Already set in the image |
| `LOG_LEVEL` | `INFO` | |

The token is never written to the log, and `/health` only replies `{"status": "ok"}`.

## Auto-ingest and Hindsight

| Variable | Default | Purpose |
|---|---|---|
| `HINDSIGHT_API_URL` | empty in code. In compose, the Hindsight container hostname set in compose (`http://<hindsight-container-name>:8888`) | Hindsight API base URL |
| `HINDSIGHT_API_TENANT_API_KEY` | empty | When empty, auto-ingest is off and the MCP server keeps running |
| `INGEST_ENABLED` | `true` | |
| `INGEST_PROJECT_BANKS` | empty | Allowlist for `projects/<bank>/` |
| `GERBANG_TIMEZONE` | `UTC` | IANA zone for LMS schedule and deadline text (`TIMEZONE` and `TZ` are fallbacks) |
| `GERBANG_LANG` | `en` | Language of LMS and preview messages: `en` or `id` (unknown values fall back to `en`) |
| `GERBANG_BANK_PROFILE` / `GERBANG_BANK_NOTES` / `GERBANG_BANK_COURSES` | `profile` / `notes` / `courses` | Bank and folder names. The profile bank is never ingested |
| `INGEST_EXCLUDE_PATHS` | empty | Comma-separated relative path prefixes excluded from auto-ingest, for example `notes/drafts,projects/app-alpha/archive` |
| `INGEST_DEBOUNCE_SECONDS` | `30` | |
| `INGEST_SCAN_INTERVAL_SECONDS` | `60` | Fallback scan (minimum 5) |
| `INGEST_REQUEST_INTERVAL_SECONDS` | `5` | Pause between API calls |
| `INGEST_ERROR_RETRY_SECONDS` | `900` | Pause before a file in `error` is retried (minimum 10) |
| `MAX_EXTRACT_MB` | `10` | File size limit for ingest and PDF/DOCX extraction (minimum 0.1) |
| `HINDSIGHT_MAX_RETRIES` | `6` | |
| `HINDSIGHT_BACKOFF_BASE_SECONDS` / `HINDSIGHT_BACKOFF_MAX_SECONDS` | `2` / `120` | |
| `HINDSIGHT_TIMEOUT_SECONDS` | `30` | |

## Write mode and upload

| Variable | Default | Purpose |
|---|---|---|
| `DRIVE_WRITE_ENABLED` | `false` | Turns on the 5 write tools and the `/upload` endpoint. The write switch in production |
| `DRIVE_WRITE_MAX_MB` | `1` | Content limit per write |
| `DRIVE_WRITE_MAX_FILE_MB` | `5` | Final file size limit after an append |
| `DRIVE_WRITE_EXTENSIONS` | `.md,.txt` | Extensions that may be written |
| `DRIVE_UPLOAD_MAX_MB` | `20` | Size limit of one `/upload` request (minimum 0.001). 20 MB = the Telegram Bot API download limit |
| `DRIVE_UPLOAD_EXTENSIONS` | `.jpg,.jpeg,.png,.webp,.heic,.gif,.pdf,.docx,.xlsx,.pptx,.doc,.xls,.ppt,.txt,.md,.csv` | Extensions that may be uploaded. Separate from `DRIVE_WRITE_EXTENSIONS` |
| `DRIVE_PROTECTED_PATHS` | empty | Extra protected paths, comma-separated (relative to the Drive root), for example `dokumen,projects/app-alpha` |

## File preview

| Variable | Default | Purpose |
|---|---|---|
| `PUBLIC_BASE_URL` | `https://drive-mcp.example.com` | Base URL of preview links. Must be `https://host` without path, query, or credentials (`http` only for `localhost`/`127.0.0.1`). An invalid value stops startup. `docker-compose.local.yml` defaults to `http://localhost:8000` |
| `PREVIEW_ENABLED` | `true` | `false`: the `create_preview_link` tool is not registered and the `/p/` routes do not exist |
| `PREVIEW_TTL_MINUTES` | `30` | Link lifetime, 1 to 1440 |
| `PREVIEW_SIGNING_KEY` | empty | Signing key, at least 24 characters. Empty: derived from `DRIVE_MCP_TOKEN` |
| `PREVIEW_MAX_MB` | `100` | Size limit of files that may be previewed (minimum 0.001). Text, code, CSV and Markdown files have a fixed limit of 5 MB |

## Live LMS tools

The live tools read Moodle directly with a web service token. They are registered only when `LMS_ENABLED=true` **and** `LMS_WS_TOKEN` is set. With the defaults (LMS off) the server has 7 tools (12 in write mode); `LMS_ENABLED=true` adds the four snapshot tools (`lms_jadwal`, `lms_tugas`, `lms_cari_materi`, `lms_status`). See [Live LMS tools](../explanation/lms-live-tools.md) for the design.

| Variable | Default | Purpose |
|---|---|---|
| `LMS_ENABLED` | `false` | Master switch (`LMS_LIVE_ENABLED` is the old name). `false`: no LMS tool is registered. `true` requires `LMS_BASE_URL` |
| `LMS_WS_TOKEN` | empty | Moodle web service token of the owner. Never logged or returned. Empty: no live tool is registered |
| `LMS_BASE_URL` | `https://lms.example.com` | Must be `https://host` with no path, query, or credentials. An invalid value stops startup and the message names the variable only |
| `LMS_GRADES_ENABLED` | `false` | `true` also registers `lms_nilai` (personal grades) |
| `LMS_LIVE_MAX_ATTACH` | `3` | Attachments read per `lms_tugas_detail` call |
| `LMS_LIVE_MAX_MB` | `8` | Size limit of one attachment or material, enforced while streaming (minimum 0.001) |
| `LMS_LIVE_TEXT_MAX_CHARS` | `6000` | Character limit of each fenced text block (minimum 100) |
| `LMS_LIVE_TIMEOUT_SECONDS` | `20` | Timeout of one LMS request (minimum 1). A tool call is cut off after three times this value |
| `LMS_LIVE_CONCURRENCY` | `2` | Maximum parallel LMS requests (minimum 1) |

## Behind the gateway

When the `gerbang-gateway` forwards LMS tool calls to this server, it connects over the Docker network with an internal Host such as `drive-mcp:8000`. The SDK's DNS rebinding check then answers **HTTP 421** unless that name is allowed. Add the internal service name to `MCP_ALLOWED_HOSTS` (the `:*` port variant is added automatically):

```
MCP_ALLOWED_HOSTS=drive-mcp.example.com,drive-mcp,localhost,127.0.0.1
```

The default value of `MCP_ALLOWED_HOSTS` is not changed, so existing deployments behave as before. The gateway sends `Authorization: Bearer <DRIVE_UPSTREAM_TOKEN>`. Set the gateway's `DRIVE_UPSTREAM_TOKEN` to the same value as this server's `DRIVE_MCP_TOKEN`.

## Compose-only

| Variable | Default | Purpose |
|---|---|---|
| `DRIVE_MOUNT_MODE` | `ro` (local only) | Only in `docker-compose.local.yml`: the mount mode of `/drive`. It does not apply to the production `docker-compose.yml` (literal `:rw` mount) |
| `LOCAL_DRIVE_PATH` | `./sample-drive` | Only in `docker-compose.local.yml`: the host folder mounted at `/drive` |

> [!NOTE]
> Coolify rejects variables in the container path of a volume definition, so `docker-compose.yml` uses literals there (`/drive:rw`, `/state`). The write protection while `DRIVE_WRITE_ENABLED=false` is in the application layer, not in the mount.

## Compose pass-through

`docker-compose.yml` only passes these variables to the container: `DRIVE_MCP_TOKEN`, `HINDSIGHT_API_URL`, `HINDSIGHT_API_TENANT_API_KEY`, `MCP_ALLOWED_HOSTS`, `INGEST_ENABLED`, `INGEST_PROJECT_BANKS`, `INGEST_EXCLUDE_PATHS`, `INGEST_DEBOUNCE_SECONDS`, `INGEST_SCAN_INTERVAL_SECONDS`, `INGEST_REQUEST_INTERVAL_SECONDS`, `MAX_EXTRACT_MB`, `DRIVE_WRITE_ENABLED`, `DRIVE_WRITE_MAX_MB`, `DRIVE_WRITE_MAX_FILE_MB`, `DRIVE_WRITE_EXTENSIONS`, `DRIVE_PROTECTED_PATHS`, `PUBLIC_BASE_URL`, `PREVIEW_ENABLED`, `PREVIEW_TTL_MINUTES`, `PREVIEW_SIGNING_KEY`, `PREVIEW_MAX_MB`, `LMS_LIVE_ENABLED`, `LMS_WS_TOKEN`, `LMS_BASE_URL`, `LMS_GRADES_ENABLED`, `LMS_LIVE_MAX_ATTACH`, `LMS_LIVE_MAX_MB`, `LMS_LIVE_TEXT_MAX_CHARS`, `LMS_LIVE_TIMEOUT_SECONDS`, `LMS_LIVE_CONCURRENCY`, `LOG_LEVEL`.

> [!WARNING]
> These code settings are not listed in the `environment:` block of `docker-compose.yml`, so setting them in Coolify has no effect unless you add them to the compose file: `MCP_ALLOWED_ORIGINS`, `INGEST_ERROR_RETRY_SECONDS`, `HINDSIGHT_TIMEOUT_SECONDS`, `HINDSIGHT_MAX_RETRIES`, `HINDSIGHT_BACKOFF_BASE_SECONDS`, `HINDSIGHT_BACKOFF_MAX_SECONDS`, `DRIVE_UPLOAD_MAX_MB`, `DRIVE_UPLOAD_EXTENSIONS`. In particular the upload limit stays at the code defaults (20 MB and the default extension list) in a stock Coolify deployment.

Back to the [documentation index](../README.md).
