# Requirements Document: gerbang-bot

## Introduction

`gerbang-bot` is a standalone, fully self-hosted personal assistant bot that runs on the user's small VPS (2 vCPU, ~1.9 GiB RAM, managed by Coolify). It is a new repository, `AnggaPuspa/gerbang`, and it connects the pieces that already exist:

- **Gerbang Drive** (FileBrowser), whose host folder is `/data/coolify/services/<service-uuid>/data`.
- **gerbang-drive**, which watches the Drive read-only. It auto-ingests `notes/**` into the Hindsight bank `notes` and `courses/**` into bank `courses`, and it deletes the Hindsight document when a file is deleted. It tracks files in `bridge.db`.
- **Hindsight Second Brain**, a Hybrid 2-layer memory. Bank `personal` is global and protected.

The bot is one lightweight Python container. It uses Telegram long polling, so it needs no public domain, no Traefik route and no open port. It gives Budi four things:

1. **Quick Capture** from the phone into `notes/`.
2. An **OpenRouter AI Router** with multi-key rotation and a model fallback chain, kept separate from Hindsight's own LLM.
3. **Memory Q&A** (`/ask`) and a **Study Loop** (refresher + interactive quiz from bank `courses`).
4. A **silent-when-healthy pipeline monitor** plus a concise **morning brief**, both without an LLM.

### Goals

- Capture a note from Telegram in under a second, saved raw as human-readable Markdown that gerbang-drive ingests automatically.
- Answer questions from memory and run a daily study loop, using OpenRouter models that can rotate keys and fall back to other models.
- Stay silent when the pipeline is healthy and speak up only when ingest or a service fails.
- Keep a strict single-user security boundary and never write to Hindsight directly.

### Non-Goals (MVP)

- Modifying `gerbang-drive` or its read-only `/drive` mount.
- Writing, updating or deleting anything in Hindsight through its API, especially bank `personal`.
- LLM rewriting, summarizing or auto-tagging of captured notes.
- Multi-user support, groups or channels.
- Voice notes and hashtag routing (these are **Phase 2**, see Requirement 15).
- Autonomous outbound actions such as sending email, merging PRs or deploying.

### Conventions

- Spec and code language: English.
- All user-facing Telegram copy is **casual, warm Indonesian**. Examples are given in this document and are normative in tone.
- All times shown to the user and all schedules use **the configured time zone (`UTC`, UTC+08:00)**.
- "User" means the single allowed Telegram user (`TELEGRAM_ALLOWED_USER_ID`).

---

## Requirements

### Requirement 1: Repository, Runtime and Deployment

**User Story:** As the user, I want a small standalone bot repo deployed on my Coolify VPS, so that it runs reliably next to my existing services without changing them.

#### Acceptance Criteria

1. THE system SHALL be a new repository `AnggaPuspa/gerbang` and SHALL NOT require any code, config or mount change in `gerbang-drive`.
2. THE system SHALL run on Python 3.12 (`python:3.12-slim` base image).
3. THE system SHALL use `python-telegram-bot` (async) with **long polling** (`run_polling`) and SHALL NOT open any listening port or require a domain or reverse-proxy route.
4. THE system SHALL use `APScheduler` `AsyncIOScheduler` with timezone `UTC` for scheduled jobs.
5. THE system SHALL use `httpx.AsyncClient` for all outbound HTTP (OpenRouter, Hindsight, gerbang-drive, GitHub).
6. THE system SHALL persist its own state in SQLite at `state/bot.db` (container path `/state/bot.db`), on a writable volume owned by uid/gid 1000.
7. THE `docker-compose.yml` SHALL set `user: "1000:1000"`, `mem_limit: 150m`, `cap_drop: [ALL]`, `security_opt: ["no-new-privileges:true"]`, `restart: unless-stopped`, and SHALL set `read_only: true` for the root filesystem with a small `tmpfs` at `/tmp`.
8. THE `docker-compose.yml` SHALL NOT declare `ports:`, Traefik labels or a domain.
9. THE repository SHALL include `.env.example` listing every variable with a safe placeholder or default and no real secret, plus a `README.md` with setup and deployment steps for Coolify.
10. IF a required environment variable is missing or invalid, THEN THE system SHALL exit at startup with a non-zero code and a log line naming the variable, without printing its value.

### Requirement 2: Single-User Access Control

**User Story:** As the user, I want only my Telegram account to be able to use the bot, so that nobody else can read my memory or write notes.

#### Acceptance Criteria

1. THE system SHALL require `TELEGRAM_ALLOWED_USER_ID` as a positive integer.
2. IF `TELEGRAM_ALLOWED_USER_ID` is unset, empty or not a positive integer, THEN THE system SHALL refuse to start.
3. WHEN a message, edited message or callback query arrives from any Telegram user ID other than `TELEGRAM_ALLOWED_USER_ID`, THE system SHALL silently drop it, send no reply, and write nothing to disk.
4. WHEN an update has no identifiable sender (for example a channel post), THE system SHALL silently drop it.
5. THE system SHALL apply the allowlist check as the first handler in group `-1`, before any feature handler runs.
6. THE system SHALL run exactly one instance (Compose `replicas`/`deploy` left at 1, no horizontal scaling) to avoid Telegram `409 Conflict`.
7. IF Telegram returns `409 Conflict` during polling, THEN THE system SHALL log an error that another instance may be polling and SHALL retry with backoff instead of crashing in a tight loop.

### Requirement 3: Filesystem and Secret Safety

**User Story:** As the user, I want the bot to be physically unable to touch anything outside `notes/` and unable to leak my keys, so that a bug cannot damage my Drive or expose credentials.

#### Acceptance Criteria

1. THE container SHALL mount **only** the `notes` subfolder as writable: `/data/coolify/services/<service-uuid>/data/notes:/data/notes`.
2. THE container SHALL NOT mount the Drive root, so it physically cannot touch `courses/`, `projects/` or `dokumen/`.
3. THE container SHALL mount gerbang-drive's state **read-only**: `/data/drive-mcp/state/bridge.db:/data/drive-mcp-state/bridge.db:ro`. The host path SHALL be overridable through the Compose variable `DRIVE_MCP_STATE_HOST_PATH`, because the real location depends on where the gerbang-drive Compose project lives.
4. THE system SHALL generate every capture filename itself in the form `YYYY/YYYY-MM-DD-HHMM-tg<message_id>.md` and SHALL never use text supplied by the user as a path component.
5. WHEN resolving any path under `/data/notes`, THE system SHALL reject paths that escape the root after normalization (path traversal) and SHALL refuse to follow or write through symlinks.
6. THE system SHALL never write tokens, API keys, bearer headers or full request headers to logs, error messages or Telegram replies.
7. THE system SHALL mask OpenRouter keys as their index plus the last 4 characters at most (for example `key#2 (…a1b2)`) wherever a key must be identified.
8. THE bot SHALL never ask for passwords or API keys in chat, and IF a captured message looks like a secret, THEN THE system SHALL still store it raw (no content inspection in MVP) — the README SHALL warn Budi not to send secrets to the bot.

### Requirement 4: Quick Capture to notes

**User Story:** As the user, I want to send a text, link or forwarded message to my bot and have it saved as-is in `notes/`, so that it lands in my Second Brain without me opening a laptop.

#### Acceptance Criteria

1. WHEN The user sends a plain text message that is not a command, THE system SHALL save the message text **raw**, without any LLM rewriting, summarizing or translation.
2. WHEN the message contains at least one URL, THE system SHALL store it with `kind: link`. WHEN the message is forwarded, THE system SHALL store it with `kind: forward` (forward takes precedence over link). Otherwise THE system SHALL store it with `kind: text`.
3. WHEN a message has a caption (for example a photo with caption) in MVP, THE system SHALL save the caption as text. WHEN a message has no text or caption (sticker, photo without caption, voice), THE system SHALL reply `Jenis pesan ini belum didukung di versi ini. Kirim teks, link, atau forward ya.`
4. THE system SHALL write the file atomically: write to a hidden temp file in the same target directory, `fsync`, then `os.replace` it to the final name.
5. THE file path SHALL be `/data/notes/YYYY/YYYY-MM-DD-HHMM-tg<message_id>.md`, with date and time taken from the Telegram message date converted to UTC. The year folder SHALL be created if missing.
6. THE file SHALL start with YAML frontmatter containing exactly these keys: `source: telegram`, `tg_message_id: <int>`, `captured_at: <ISO-8601 with +08:00>`, `kind: text|link|forward`, `tags: [telegram, capture]`, followed by the raw message text.
7. THE system SHALL be idempotent: it SHALL record each saved `tg_message_id` in the SQLite table `captured_messages`, and IF the same `tg_message_id` is received again (for example after a restart replays updates), THEN THE system SHALL NOT create a second file.
8. WHEN a capture is saved, THE system SHALL reply `✅ Tersimpan: notes/YYYY/YYYY-MM-DD-HHMM-tg<message_id>.md` with an inline button **Hapus**.
9. IF writing the file fails (for example the mount is not writable), THEN THE system SHALL reply `⚠️ Gagal menyimpan catatan. Coba kirim lagi sebentar lagi ya.` and SHALL NOT record the `tg_message_id` as captured.
10. THE system SHALL leave ingestion to gerbang-drive, which watches `notes/**` and ingests into bank `notes`. The bot SHALL NOT call any Hindsight write endpoint.

### Requirement 5: Delete, Undo and Last Captures

**User Story:** As the user, I want to remove a note I sent by mistake with one tap, so that it also disappears from Hindsight through the existing sync.

#### Acceptance Criteria

1. WHEN Budi taps **Hapus** on a capture confirmation, THE system SHALL delete that capture's file if it exists, mark it deleted in `captured_messages`, and edit the confirmation message to `🗑️ Dihapus: notes/...`.
2. WHEN a capture file is deleted, gerbang-drive SHALL detect the removal and delete the matching document (`drive:<rel_path>`) from bank `notes`. The bot SHALL NOT delete from Hindsight itself.
3. WHEN The user sends `/undo`, THE system SHALL delete the most recent capture that is not already deleted and reply `↩️ Catatan terakhir dihapus: notes/...`.
4. IF there is no capture to undo, THEN THE system SHALL reply `Belum ada catatan yang bisa dihapus.`
5. WHEN The user sends `/last`, THE system SHALL list up to the 5 most recent non-deleted captures, each with its UTC time, path and a short preview (first ~60 characters), or reply `Belum ada catatan tersimpan.`
6. WHEN a delete is requested for a file that is already gone, THE system SHALL treat it as deleted and reply that it is already gone, without error.
7. THE delete operation SHALL apply the same path and symlink checks as Requirement 3.

### Requirement 6: OpenRouter AI Router (Multi-Key Rotation and Model Fallback)

**User Story:** As the user, I want the bot's AI to use OpenRouter with several API keys and several models, so that it keeps working when one key runs out of quota or one model is slow, independently of Hindsight's own LLM.

#### Acceptance Criteria

1. THE system SHALL implement the AI layer in `app/ai/openrouter.py` and call the OpenAI-compatible endpoint `https://openrouter.ai/api/v1/chat/completions`.
2. THE AI layer SHALL be separate from Hindsight's LLM configuration and SHALL NOT share keys with Hindsight.
3. THE system SHALL read `OPENROUTER_API_KEYS` as a comma-separated list of one or more keys.
4. THE system SHALL rotate keys **round-robin** across requests, skipping keys that are in cooldown.
5. WHEN a request fails with HTTP `401`, `402`, `429` or `5xx`, or with a timeout or network error, THE system SHALL put that key in cooldown and retry with the next healthy key.
6. THE cooldown SHALL be configurable: default `OPENROUTER_COOLDOWN_RATE_LIMIT_SECONDS=60` for `429` and `5xx`/timeout/network errors, and default `OPENROUTER_COOLDOWN_AUTH_SECONDS=900` (15 min) for `401` and `402`. IF the response includes a `Retry-After` header, THEN THE system SHALL use it for `429` when it is longer than the default.
7. THE system SHALL read `OPENROUTER_MODELS` as a comma-separated, ordered fallback chain (primary, fallback 1, fallback 2, ...).
8. WHEN all healthy keys fail for the current model, or the current model returns a model-level error (for example `404` model not found or `400` invalid model), THE system SHALL try the next model in the chain.
9. THE system SHALL apply a per-request timeout from `OPENROUTER_TIMEOUT_SECONDS` (default `30`).
10. IF every key and model combination fails, THEN THE system SHALL raise a single typed error, and the calling feature SHALL reply in Indonesian, for example `😵 AI lagi nggak bisa dihubungi sekarang. Coba lagi beberapa menit ya.`
11. THE system SHALL keep cooldown state in memory, and MAY persist it in SQLite so cooldowns survive a restart.
12. THE system SHALL never log raw keys (see Requirement 3.7).
13. WHEN The user sends `/model`, THE system SHALL reply read-only with the configured model chain in order, the number of configured keys, the number of currently healthy keys, and the model that last succeeded, without printing any key.
14. IF `OPENROUTER_API_KEYS` or `OPENROUTER_MODELS` is empty, THEN capture, `/status`, `/last`, `/undo` and the monitor SHALL still work, and AI commands (`/ask`, `/refresher`, `/quiz`, answers) SHALL reply `AI belum dikonfigurasi.`

### Requirement 7: Hindsight Read-Only Access and Bank Allowlist

**User Story:** As the user, I want the bot to only read from the memory banks I allow, and never write to Hindsight, so that my `personal` bank and project memories stay clean.

#### Acceptance Criteria

1. THE system SHALL connect to the Hindsight HTTP API using `HINDSIGHT_API_BASE_URL` (internal Docker URL such as `http://hindsight:8888`, or `https://mcp.example.com`) and `HINDSIGHT_API_TENANT_API_KEY` sent as a bearer token.
2. THE Hindsight client SHALL expose **read operations only**: `GET /health`, `POST /v1/default/banks/{bank_id}/memories/recall`, `GET /v1/default/banks/{bank_id}/memories/list`, and `GET /v1/default/banks/{bank_id}/operations`.
3. THE Hindsight client SHALL NOT implement retain, delete, update, reflect-with-write, operation retry or any other mutating call.
4. THE system SHALL allow reads only on banks in `HINDSIGHT_READ_BANKS` (default `notes,courses`; project banks `wiki-beta,quiz-gamma,app-delta,app-alpha` MAY be added).
5. THE system SHALL always refuse bank `personal` and any bank not in the allowlist, even if configured in `HINDSIGHT_READ_BANKS`.
6. IF a request names a bank that is not allowed, THEN THE system SHALL reply `Bank itu nggak bisa diakses dari bot ini.` and SHALL NOT call Hindsight.

### Requirement 8: Memory Q&A (`/ask`)

**User Story:** As the user, I want to ask my notes and course material from my phone, so that I can find what I saved without opening the dashboard.

#### Acceptance Criteria

1. WHEN The user sends `/ask <question>`, THE system SHALL recall relevant facts from the default banks `notes` and `courses`.
2. WHEN The user sends `/ask #<bank> <question>`, THE system SHALL recall only from that bank, subject to Requirement 7.
3. WHEN The user sends `/ask` without a question, THE system SHALL reply with usage help: `Contoh: /ask apa itu normalisasi database? atau /ask #courses jelaskan ERD`.
4. THE system SHALL pass the recalled facts, with their bank and source document, to the OpenRouter AI Router and ask for a concise Indonesian answer grounded only in those facts.
5. THE answer SHALL cite its sources (bank and document path, for example `courses · drive:courses/basis-data.pdf`) when available.
6. IF recall returns no relevant facts, THEN THE system SHALL reply plainly, for example `Aku nggak nemu apa-apa soal itu di catatanmu.`, and SHALL NOT invent an answer.
7. IF Hindsight is unreachable, THEN THE system SHALL reply `⚠️ Hindsight lagi nggak bisa diakses.`
8. Plain text that is not a command SHALL always be treated as Quick Capture, never as a question, so capture stays predictable.

### Requirement 9: Study Refresher and Interactive Quiz

**User Story:** As the user, I want a short daily refresher and a quick quiz from my course material, and feedback on my answers, so that I review `courses` regularly before exams.

#### Acceptance Criteria

1. THE system SHALL run a scheduled study job on weekdays at `STUDY_REFRESHER_TIME` (default `08:00` UTC), enabled by `STUDY_REFRESHER_ENABLED` (default `true`).
2. WHEN The user sends `/refresher`, THE system SHALL run the same flow on demand.
3. THE system SHALL fetch varied concepts from bank `courses` and SHALL record recently used memory IDs in SQLite so the same concepts are not repeated until the pool is exhausted.
4. THE system SHALL use the OpenRouter AI Router to format **3 Konsep Singkat + 1 Kuis Cepat** in casual Indonesian, and SHALL NOT reveal the quiz answer in that message.
5. THE system SHALL store the active quiz (question, expected answer or key points, source references, Telegram message ID of the quiz message, creation time) in SQLite.
6. WHEN Budi replies to the quiz message, or sends `/jawab <answer>` while a quiz is active, THE system SHALL send the question, the expected answer and the user's answer to OpenRouter, and SHALL reply with a concise Indonesian grading and explanation.
7. IF `/jawab` is sent with no active quiz, THEN THE system SHALL reply `Belum ada kuis aktif. Ketik /quiz buat mulai.`
8. WHEN The user sends `/quiz`, THE system SHALL send only 1 quick quiz question (answer hidden) from `courses`.
9. IF bank `courses` has no usable memories, THEN THE system SHALL send `Belum ada materi di bank courses buat direview.` instead of generating content.
10. IF the AI is unavailable during the scheduled job, THEN THE system SHALL log the failure and skip that day's refresher without crashing. It MAY send `😵 Refresher hari ini gagal dibuat karena AI nggak bisa dihubungi.`

### Requirement 10: Silent-When-Healthy Pipeline Monitor (Non-LLM)

**User Story:** As the user, I want to be told only when the memory pipeline breaks, so that failed ingests do not go unnoticed and healthy days stay quiet.

#### Acceptance Criteria

1. THE system SHALL run a scheduled health check without any LLM call, on the cron schedule `HEALTHCHECK_CRON` (default `0 9,14,19 * * 1-5`, UTC), enabled by `HEALTHCHECK_ENABLED` (default `true`).
2. THE check SHALL call `GET /health` on Hindsight and on gerbang-drive (`DRIVE_MCP_HEALTH_URL`) and SHALL expect HTTP 200.
3. THE check SHALL open `bridge.db` strictly read-only and count rows per `bank_id` and `status` (`pending`, `synced`, `error`, `deleting`) for banks `courses` and `notes`. Rows with status `error` SHALL count as failed.
4. THE check SHALL treat a `bridge.db` row as stuck when it is `pending` and has been waiting longer than `INGEST_STUCK_MINUTES` (default `60`), measured from `queued_at` (falling back to `updated_at`).
5. THE check SHALL query the Hindsight operations API for banks `courses` and `notes` and detect operations with status `failed`, and operations `pending`/`processing` older than `INGEST_STUCK_MINUTES`.
6. WHILE every check is healthy, THE system SHALL send **no** Telegram message.
7. WHEN a check finds a failure or a state transition from healthy to unhealthy, THE system SHALL send an alert in Indonesian that names the problem, for example `🚨 Pipeline memori bermasalah (19:00 UTC)` followed by the failing items.
8. THE system SHALL deduplicate alerts: the same ongoing failure SHALL NOT be re-sent more often than `ALERT_COOLDOWN_MINUTES` (default `360`), and a changed failure SHALL be sent immediately.
9. WHEN a previously failing check becomes healthy again, THE system SHALL send one recovery message, for example `✅ Pipeline memori sudah normal lagi.`
10. IF `bridge.db` cannot be read, THEN THE system SHALL report that as a monitor problem rather than crash.

### Requirement 11: `/status` Command (Non-LLM)

**User Story:** As the user, I want one command that shows the state of my capture and memory pipeline, so that I can check it quickly from my phone.

#### Acceptance Criteria

1. WHEN The user sends `/status`, THE system SHALL reply without calling any LLM with:
   - number of captures saved today (UTC) and deleted today,
   - Hindsight health and gerbang-drive health,
   - pending, stuck and failed/error ingest counts for `courses` and `notes`,
   - OpenRouter healthy key count out of configured keys, and the last successful model.
2. THE reply SHALL be in Indonesian and show the check time in UTC.
3. IF one data source fails, THEN THE system SHALL still show the others and mark the failed source as `tidak terbaca`.

### Requirement 12: Concise Morning Brief (Non-LLM, Optional)

**User Story:** As the user, I want a short morning overview of my notes and pipeline, so that I start the day knowing whether anything needs attention.

#### Acceptance Criteria

1. WHERE `MORNING_BRIEF_ENABLED=true` (default `false`), THE system SHALL send a brief on weekdays at `MORNING_BRIEF_TIME` (default `07:45` UTC).
2. THE brief SHALL be built without an LLM and SHALL contain: captures yesterday and today, and a warning if any ingest is failed or stuck.
3. WHERE `GITHUB_TOKEN` and `GITHUB_REPOS` (comma-separated `owner/repo`) are set, THE brief SHALL add a read-only summary of open pull requests per repository (count and titles, max 5 per repo) using `GET /repos/{owner}/{repo}/pulls?state=open`.
4. IF GitHub fails, THEN THE brief SHALL still be sent with the GitHub section marked unavailable.
5. THE brief SHALL stay short (under ~15 lines).

### Requirement 13: Commands Overview

**User Story:** As the user, I want a help command listing what the bot can do.

#### Acceptance Criteria

1. WHEN The user sends `/start` or `/help`, THE system SHALL reply in Indonesian with the command list: any text/link/forward = save note, `/last`, `/undo`, `/ask`, `/refresher`, `/quiz`, `/jawab`, `/status`, `/model`, `/help`.
2. WHEN The user sends an unknown command, THE system SHALL reply `Perintah nggak dikenal. Ketik /help buat lihat daftar perintah.`

### Requirement 14: Reliability, Resources and Observability

**User Story:** As the user, I want the bot to stay small and stable on my 1.9 GiB VPS.

#### Acceptance Criteria

1. THE container SHALL stay within `mem_limit: 150m` under normal use.
2. THE system SHALL log to stdout at `LOG_LEVEL` (default `INFO`) with timestamps, and logs SHALL never contain secrets.
3. WHEN an unhandled exception occurs in a handler, THE system SHALL log it and reply `⚠️ Ada error internal. Coba lagi ya.` to Budi, without crashing the process.
4. THE scheduler SHALL use `coalesce=True` and `max_instances=1` per job so missed runs do not pile up.
5. THE SQLite database SHALL use WAL mode and a schema version, and SHALL create its tables idempotently at startup.

### Requirement 15: Phase 2 (After About One Week of MVP Use)

**User Story:** As the user, I want later additions to be planned but kept out of the first version, so that the MVP stays simple.

#### Acceptance Criteria

1. **Voice note capture (Phase 2):** WHEN The user sends a voice note (`.ogg`, ≤ 20 MB), THE system SHALL transcribe it with a cloud transcription API, using a technical glossary prompt, and SHALL save the raw transcript to `notes/` with `kind: voice`, without LLM rewriting. Local Whisper SHALL NOT be used on the VPS.
2. **Hashtag routing (Phase 2):** WHEN a capture starts with an allowlisted hashtag such as `#app-alpha`, THE system SHALL be able to route it to `projects/app-alpha/` only if that target is allowlisted. This requires a deliberate, separately reviewed mount change and SHALL never target `personal`.
3. Phase 2 items SHALL NOT be implemented in the MVP tasks.

---

## Environment Variables

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes | — | Bot token from @BotFather |
| `TELEGRAM_ALLOWED_USER_ID` | yes | — | the user's numeric Telegram user ID |
| `TZ` | no | `UTC` | Timezone |
| `NOTES_DIR` | no | `/data/notes` | Writable capture folder |
| `BRIDGE_DB_PATH` | no | `/data/drive-mcp-state/bridge.db` | Read-only gerbang-drive state |
| `STATE_DB_PATH` | no | `/state/bot.db` | Bot SQLite |
| `OPENROUTER_API_KEYS` | for AI | — | Comma-separated keys |
| `OPENROUTER_MODELS` | for AI | — | Ordered model fallback chain |
| `OPENROUTER_BASE_URL` | no | `https://openrouter.ai/api/v1` | API base |
| `OPENROUTER_TIMEOUT_SECONDS` | no | `30` | Per-request timeout |
| `OPENROUTER_COOLDOWN_RATE_LIMIT_SECONDS` | no | `60` | Cooldown for 429/5xx/timeout |
| `OPENROUTER_COOLDOWN_AUTH_SECONDS` | no | `900` | Cooldown for 401/402 |
| `HINDSIGHT_API_BASE_URL` | yes | `http://hindsight:8888` | Hindsight API |
| `HINDSIGHT_API_TENANT_API_KEY` | yes | — | Hindsight bearer token |
| `HINDSIGHT_READ_BANKS` | no | `notes,courses` | Read allowlist (never `personal`) |
| `DRIVE_MCP_HEALTH_URL` | no | `http://drive-mcp:8000/health` | gerbang-drive health |
| `HEALTHCHECK_ENABLED` | no | `true` | Monitor toggle |
| `HEALTHCHECK_CRON` | no | `0 9,14,19 * * 1-5` | Monitor schedule (UTC) |
| `INGEST_STUCK_MINUTES` | no | `60` | Stuck threshold |
| `ALERT_COOLDOWN_MINUTES` | no | `360` | Alert dedupe window |
| `STUDY_REFRESHER_ENABLED` | no | `true` | Study job toggle |
| `STUDY_REFRESHER_TIME` | no | `08:00` | Study job time (the configured time zone, Mon–Fri) |
| `MORNING_BRIEF_ENABLED` | no | `false` | Brief toggle |
| `MORNING_BRIEF_TIME` | no | `07:45` | Brief time (the configured time zone, Mon–Fri) |
| `GITHUB_TOKEN` | no | — | Optional read-only PR summary |
| `GITHUB_REPOS` | no | — | `owner/repo,owner/repo` |
| `LOG_LEVEL` | no | `INFO` | Log verbosity |
