# Gerbang Drive ↔ Hindsight MCP Bridge

A single Python container that gives AI clients live access to a personal Drive over MCP and keeps Hindsight memory in sync with it.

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

**You are here:** `gerbang-drive` - the Gerbang Drive MCP server, file preview web app, and auto-ingest bridge into Hindsight.

## How it works

One container runs two things:

1. **Live Gerbang Drive MCP server** (Streamable HTTP, stateless) at `https://drive-mcp.example.com/mcp`. By default it only reads the Gerbang Drive (FileBrowser Quantum). With `DRIVE_WRITE_ENABLED=true` it can also create, append, move and delete files ([write tools](docs/reference/write-tools.md)) and accept binary uploads through `/upload` ([binary upload](docs/reference/binary-upload.md)).
2. **Auto-ingest watcher** that monitors `/drive` and sends documents to the Hindsight Memory Bank (API v1.4.0). A document deleted from the Drive is also deleted from Hindsight.

```mermaid
flowchart LR
    C[MCP client] -->|"Bearer token, /mcp"| S[Gerbang Drive MCP server]
    BOT[gerbang-bot] -->|"/upload, create_preview_link"| S
    S <-->|"read, optional write"| D[(Drive folder)]
    W[Auto-ingest watcher] -->|watch| D
    W -->|retain, delete| H[(Hindsight)]
    S --- W
    U[Telegram user] -->|"signed link /p/token"| S
```

Resource target: a VPS with 2 GB RAM and `mem_limit: 200m`. Idle without auto-ingest, the process uses about 75 MB (measured locally).

## Features

- Read tools for the Drive: `list_files`, `get_file_info`, `read_file`, `search_files` ([MCP tools](docs/reference/mcp-tools.md)).
- Read-only LMS tools: `lms_jadwal`, `lms_tugas`, `lms_cari_materi`, `lms_status`.
- Optional live LMS tools, off by default (`LMS_LIVE_ENABLED` and `LMS_WS_TOKEN`): `lms_tugas_detail`, `lms_baca_materi`, `lms_materi_baru`, `lms_pengumuman`, `lms_quiz`, and `lms_nilai` with `LMS_GRADES_ENABLED` ([design](docs/explanation/lms-live-tools.md)).
- Optional write tools, off by default: `write_file`, `append_file`, `create_folder`, `move_path`, `delete_path`.
- Binary upload through `PUT|POST /upload` with magic byte checks.
- Temporary signed file preview links (`create_preview_link`, routes under `/p/`).
- Auto-ingest of `.md`, `.txt`, `.pdf` and `.docx` into Hindsight banks, with delete sync ([rules](docs/reference/auto-ingest.md)).
- Hardened container: read-only root filesystem, uid 1000, no capabilities, Bearer auth with `hmac.compare_digest`.

## Prerequisites

- Python 3.12+ for a local run without Docker, or Docker with Compose.
- A Drive data folder (FileBrowser Quantum). A sample is in `sample-drive/`.
- For auto-ingest: a Hindsight server and its tenant API key. Without the key the MCP server still runs.
- For deploy: a server with Coolify, Traefik and a DNS record. See [Deploy to Coolify](#deploy-to-coolify).

## Quick start (local)

1. Create a virtual environment and install the dependencies:

   ```bash
   python -m venv .venv
   .venv/bin/pip install -r requirements-dev.txt     # Windows: .venv\Scripts\pip
   ```

2. Set the token (at least 24 characters) and point the server at the sample Drive:

   ```bash
   export DRIVE_MCP_TOKEN="$(openssl rand -hex 24)"
   export DRIVE_ROOT=./sample-drive STATE_DB=./state/bridge.db
   ```

3. Start the server:

   ```bash
   .venv/bin/uvicorn --factory app.main:create_app --port 8000
   ```

4. Check it from another terminal. `/health` answers `{"status": "ok"}` and `/mcp` without a token answers `401`:

   ```bash
   curl -s http://localhost:8000/health
   curl -s -o /dev/null -w "%{http_code}\n" -X POST http://localhost:8000/mcp     # 401
   ```

With Docker, run `docker compose -f docker-compose.local.yml up --build`. More detail, the `tools/call` example and the test suite are in [Development](docs/getting-started/development.md). Run the tests with `.venv/bin/pytest`.

## Configuration

The server reads environment variables once at startup. These are the required and most common ones. The full table is in the [configuration reference](docs/reference/configuration.md).

| Variable | Default | Purpose |
|---|---|---|
| `DRIVE_MCP_TOKEN` | required | Bearer token for `/mcp`, at least 24 characters |
| `HINDSIGHT_API_URL` | empty in code. In compose, the Hindsight container hostname set in compose | Hindsight API base URL |
| `HINDSIGHT_API_TENANT_API_KEY` | empty | When empty, auto-ingest is off and the MCP server keeps running |
| `MCP_ALLOWED_HOSTS` | `drive-mcp.example.com,localhost,127.0.0.1` | Host header allowlist |
| `INGEST_ENABLED` | `true` | Turn auto-ingest on or off |
| `INGEST_PROJECT_BANKS` | `wiki-beta,quiz-gamma,app-delta,app-alpha` | Allowlist for `projects/<bank>/` |
| `INGEST_EXCLUDE_PATHS` | empty | Comma-separated path prefixes excluded from auto-ingest |
| `DRIVE_WRITE_ENABLED` | `false` | Turns on the 5 write tools and `/upload` |
| `PUBLIC_BASE_URL` | `https://drive-mcp.example.com` | Base URL of preview links |
| `PREVIEW_ENABLED` | `true` | `false` removes the preview tool and the `/p/` routes |
| `PREVIEW_SIGNING_KEY` | empty | Separate signing key (at least 24 characters). Empty: derived from `DRIVE_MCP_TOKEN` |
| `LMS_LIVE_ENABLED` / `LMS_WS_TOKEN` | `false` / empty | Both are needed to register the live LMS tools. See the [configuration reference](docs/reference/configuration.md#live-lms-tools) |

## Deploy to Coolify

The full guide is [Deploy to Coolify](docs/guides/deploy-coolify.md). In short:

1. **DNS.** Add an A record for `drive-mcp.example.com` that points to your server. Use your own domain for your deployment.
2. **Resource type.** Create a Docker Compose resource from this repository (`docker-compose.yml`). Leave the Coolify domain field empty, because the Traefik labels in the compose file do the routing.
3. **Host folder and permissions.** The `./state` folder and the Drive data folder must be writable by uid/gid 1000.

   ```bash
   cd /data/coolify/applications/<uuid-resource>   # the folder where ./state is created
   mkdir -p state && sudo chown -R 1000:1000 state
   ```

4. **Environment.** Set `DRIVE_MCP_TOKEN` and `HINDSIGHT_API_TENANT_API_KEY`. Leave `DRIVE_WRITE_ENABLED` unset for now.
5. **Networks.** The container joins the external networks `coolify` and `<hindsight-network>`. The default `HINDSIGHT_API_URL` points at `<hindsight-container-name>`. Edit both in the compose file to match your Hindsight install.
6. **Domain and Traefik.** The `Host(...)` labels route HTTP (redirected) and HTTPS with `certresolver=letsencrypt` to port `8000`. The `/p/` preview routes need no extra label.
7. **Verify.** Both checks should print `{"status":"ok"}` and then `401`:

   ```bash
   curl -s https://drive-mcp.example.com/health
   curl -s -o /dev/null -w "%{http_code}\n" -X POST https://drive-mcp.example.com/mcp
   ```

> [!WARNING]
> Coolify rejects variables in the container path of a volume definition. The compose file therefore uses literals (`/drive:rw`, `/state`). Do not replace them with variables.

To turn on writing and uploads, follow [Enable write mode](docs/guides/enable-write-mode.md).

## Usage: connect clients

Add the server to your MCP client. Example for Kiro (`~/.kiro/settings/mcp.json`, inside `mcpServers`):

```json
"gerbang-drive": {
  "url": "https://drive-mcp.example.com/mcp",
  "headers": { "Authorization": "Bearer ${DRIVE_MCP_TOKEN}" },
  "disabled": false
}
```

The LMS tools are read-only, so you can add them to `autoApprove`. Do not add write tools. See [Connect MCP clients](docs/guides/connect-clients.md).

## Troubleshooting

- **421 Misdirected Request.** The Host header is not in `MCP_ALLOWED_HOSTS`. Add it.
- **401.** The `Authorization: Bearer <token>` header is missing or wrong.
- **`Cannot open the state database ...` in the log.** `./state` is not writable by uid 1000. Run `sudo chown -R 1000:1000 state` and redeploy.
- **`permission denied` when writing or reading.** The Drive folder is not owned by or readable for uid 1000. Check with `ls -ln`.
- **`the drive is mounted read-only`.** The `/drive` mount is `ro`. Change `:ro` to `:rw` in `docker-compose.yml`, or set `DRIVE_MOUNT_MODE=rw` locally.
- **`watcher_running: false`.** The watchdog could not start (inotify limit). The 60-second scan still ingests. Raise the limit with `sysctl fs.inotify.max_user_watches=524288`.
- **LMS tool answers `missing` or `stale`.** The bot has not written, or has stopped updating, `courses/_lms/snapshot.json`. Check the bot and run `/lms` in Telegram.
- **A file stays in `error`.** Call `trigger_ingest` for that path, or change the file.

More items are in [Troubleshooting](docs/operations/troubleshooting.md).

## Documentation

The index is [docs/README.md](docs/README.md). Main pages:

- [System overview](docs/system-overview.md): how the three Second Brain services fit together.
- [Development](docs/getting-started/development.md): local run, quick test, test suite.
- [Deploy to Coolify](docs/guides/deploy-coolify.md): DNS, compose, permissions, Traefik, verification.
- [Enable write mode](docs/guides/enable-write-mode.md): turn on write tools and uploads.
- [Connect MCP clients](docs/guides/connect-clients.md): Kiro example and `autoApprove`.
- [Configuration](docs/reference/configuration.md): every environment variable.
- [MCP tools](docs/reference/mcp-tools.md), [Write tools](docs/reference/write-tools.md): tool reference.
- [Binary upload](docs/reference/binary-upload.md), [File preview](docs/reference/file-preview.md): HTTP routes.
- [Auto-ingest rules](docs/reference/auto-ingest.md): folders, banks, flow, delete sync.
- [Code structure](docs/reference/structure.md): the `app/` layout.
- [Troubleshooting](docs/operations/troubleshooting.md): symptoms, causes, fixes.
- [Binary upload design](docs/binary-upload-design.md), [File preview design](docs/file-preview-design.md): design records.
- [Migration map](docs/readme-migration-map.md): where each old README section went.

## Security notes

- The Bearer token is never written to the log, and `/health` only replies `{"status": "ok"}`.
- Write mode is off by default. When off, the write tools are not registered and `/upload` answers 403.
- One token grants read, write and delete once write mode is on. Keep it secret and keep write tools out of `autoApprove`.
- Preview links are bearer links: anyone holding one can read that file until it expires.
- Paths are checked against `..`, NUL bytes and symlinks, and writes use `dir_fd` with `O_NOFOLLOW`.

## License and third-party notices

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for the licenses of the bundled viewer libraries.
