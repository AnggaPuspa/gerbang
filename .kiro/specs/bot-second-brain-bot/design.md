# Design Document: gerbang-bot

## Overview

`gerbang-bot` is a single-process, single-user Telegram bot in Python 3.12. It runs as one hardened Docker container on the user's Coolify VPS. It uses long polling, so it needs no domain and no port. It writes raw Markdown captures into Gerbang Drive's `notes/` folder, and the existing **gerbang-drive** ingests them into Hindsight bank `notes`. It reads Hindsight **read-only** for Q&A and study. It calls **OpenRouter** for AI, using a router that rotates keys and falls back through a model chain. It also monitors the ingest pipeline **without an LLM** and stays silent while everything is healthy.

Design principles:

- **Simple and transparent:** notes are plain `.md` files that a human can read and edit.
- **Raw capture:** no LLM touches captured text.
- **Read-only toward Hindsight:** the bot never writes to Hindsight. Deletions propagate through gerbang-drive.
- **Least privilege:** write access only to `notes/`, read-only access to `bridge.db`, one allowed Telegram user.
- **Quiet by default:** scheduled monitors speak only on problems.

## Architecture

```mermaid
flowchart LR
  TG[Telegram on phone] <-->|long polling| BOT[gerbang-bot]
  BOT -->|atomic write / delete .md| NOTES[Gerbang Drive: notes/]
  NOTES -->|watch, auto-ingest, sync delete| DMCP[gerbang-drive]
  DMCP --> HS[(Hindsight Second Brain)]
  BOT -->|read-only: recall, list, operations, health| HS
  BOT -->|read-only SQLite| BDB[(bridge.db)]
  BOT -->|chat completions| OR[OpenRouter: key rotation + model fallback]
  BOT -.->|optional read-only open PRs| GH[GitHub API]
  BOT --- STATE[(state/bot.db)]
```

### Runtime Components

| Component | Library / tech | Responsibility |
|---|---|---|
| Bot runtime | `python-telegram-bot` v21+ (async) | Long polling, handlers, inline buttons |
| Scheduler | `APScheduler` `AsyncIOScheduler(timezone="Asia/Makassar")` | Study refresher, health monitor, morning brief |
| HTTP | `httpx.AsyncClient` | OpenRouter, Hindsight, gerbang-drive, GitHub |
| Bot state | `sqlite3` (WAL) at `/state/bot.db` | Captures, quiz state, study history, alert state, key cooldowns |
| Pipeline state | `sqlite3` read-only on `bridge.db` | Ingest status of gerbang-drive |

### Repository Layout

```
gerbang-bot/
├── app/
│   ├── __init__.py
│   ├── main.py              # startup, config validation, polling, scheduler wiring
│   ├── config.py            # env parsing + validation
│   ├── security.py          # allowlist gate, path safety
│   ├── store.py             # bot.db schema + queries
│   ├── capture/
│   │   ├── writer.py        # filename, frontmatter, atomic write, safe delete
│   │   └── handlers.py      # text/link/forward capture, Hapus callback, /last, /undo
│   ├── ai/
│   │   └── openrouter.py    # key rotation, cooldowns, model fallback, /model
│   ├── memory/
│   │   ├── hindsight.py     # read-only Hindsight client + bank allowlist
│   │   └── ask.py           # /ask
│   ├── study/
│   │   └── refresher.py     # /refresher, /quiz, scheduled job, answer grading
│   ├── monitor/
│   │   ├── bridge.py        # read-only bridge.db queries
│   │   ├── health.py        # scheduled check + alert dedupe
│   │   ├── status.py        # /status
│   │   └── brief.py         # morning brief + optional GitHub PRs
│   └── texts.py             # all Indonesian user-facing copy
├── tests/
├── .kiro/specs/bot-gerbang-bot/{requirements.md,design.md,tasks.md}
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── .dockerignore
├── requirements.txt
└── README.md
```

## Existing Systems the Bot Integrates With (Verified Facts)

These facts come from the current `gerbang-drive` source and the Hindsight 1.4.0 OpenAPI. The implementation SHALL rely on them and SHALL re-check them during deployment.

### gerbang-drive

- Mounts the Drive root **read-only** and ingests `notes/**` → bank `notes`, `courses/**` → bank `courses`, and `projects/<bank>/**` → allowlisted project banks. `dokumen/` is not ingested.
- Ingested extensions include `.md`. The Hindsight `document_id` is `drive:<rel_path>`, for example `drive:notes/2026/2026-12-22-1830-tg512.md`.
- When a file disappears, its row becomes `deleting` and the document is deleted from Hindsight.
- `GET /health` returns `{"status": "ok"}` and is exempt from bearer auth. It listens on port 8000 inside Docker.
- State DB: `STATE_DB=/state/bridge.db`, inside the Compose project's `./state` folder. It uses **WAL** journal mode.
- `bridge.db` schema (`files` table):

| Column | Type | Meaning |
|---|---|---|
| `rel_path` | TEXT PK | Path relative to Drive root |
| `bank_id` | TEXT | Target bank |
| `document_id` | TEXT | `drive:<rel_path>` |
| `status` | TEXT | `pending`, `synced`, `error`, `deleting` |
| `size`, `mtime_ns`, `sha256` | | File metadata / synced hash |
| `attempts` | INTEGER | Failed attempts |
| `last_error` | TEXT | Last error text |
| `not_before` | REAL | Next scheduled attempt (epoch seconds) |
| `queued_at` | REAL | When the row was (re)queued |
| `synced_at` | REAL | Last successful sync |
| `updated_at` | REAL | Last row update |

gerbang-drive has no `failed` status. **`error` is its failed state.**

### Hindsight HTTP API (v1.4.0)

| Purpose | Call |
|---|---|
| Health | `GET /health` (also `/health/live`, `/health/ready`) |
| Recall | `POST /v1/default/banks/{bank_id}/memories/recall` with `{"query": ..., "max_tokens": ...}`; response `results[]` items have `id`, `text`, `document_id`, `context`, `tags` |
| List memories | `GET /v1/default/banks/{bank_id}/memories/list?limit=&offset=` |
| Operations | `GET /v1/default/banks/{bank_id}/operations?status=&limit=&offset=`; statuses `pending`, `processing`, `completed`, `failed`, `cancelled`; items have `id`, `status`, `task_type`, `created_at`, `updated_at`, `error_message` |

All `/v1` calls send `Authorization: Bearer <HINDSIGHT_API_TENANT_API_KEY>`.

## Configuration

`app/config.py` parses environment variables once into a frozen `Settings` dataclass (see the table in `requirements.md`). Validation rules:

- `TELEGRAM_BOT_TOKEN`: required, non-empty.
- `TELEGRAM_ALLOWED_USER_ID`: required, must parse as an integer `> 0`; otherwise exit with code 2.
- `OPENROUTER_API_KEYS`, `OPENROUTER_MODELS`: split on commas, trim, drop empties. Empty lists disable AI features but do not stop the bot.
- `HINDSIGHT_READ_BANKS`: split on commas; `personal` and empty values are removed; if the result is empty, use `notes,courses`.
- Times (`STUDY_REFRESHER_TIME`, `MORNING_BRIEF_TIME`): `HH:MM` 24-hour.
- `HEALTHCHECK_CRON`: 5-field cron, validated with `CronTrigger.from_crontab(..., timezone="Asia/Makassar")`.

`Settings.__repr__` SHALL redact every secret field.

## Security Design

### Allowlist Gate

A `TypeHandler(Update, gate)` is registered in handler group `-1`:

```python
async def gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user is None or user.id != settings.allowed_user_id:
        raise ApplicationHandlerStop  # silent drop, no reply
```

This covers messages, edited messages, callback queries and any other update type that carries a user.

### Filesystem Boundary

- The only writable Drive mount is `notes/`. The Drive root is never mounted, so `courses/`, `projects/` and `dokumen/` are unreachable.
- `safe_path(root, rel)`:
  1. Reject absolute `rel`, `..`, NUL bytes and backslashes.
  2. Join and normalize with `os.path.normpath`.
  3. Verify `os.path.commonpath([root_real, candidate]) == root_real`, where `root_real = os.path.realpath(root)`.
  4. Walk each existing path component with `os.lstat` and reject any symlink. Open files with `O_NOFOLLOW` where applicable.
- Filenames are generated only from the WITA timestamp and the integer `message_id`.

### Secrets

- A logging filter replaces known secret values (bot token, OpenRouter keys, Hindsight key, GitHub token) with `[REDACTED]` in every log record.
- `httpx` request logging is kept at WARNING or is filtered, so `Authorization` headers are never printed.
- Keys are identified only as `key#<index>` plus optionally the last 4 characters.

## Data Model (`state/bot.db`)

```sql
PRAGMA journal_mode=WAL;
PRAGMA user_version=1;

CREATE TABLE IF NOT EXISTS captured_messages (
    tg_message_id  INTEGER PRIMARY KEY,
    rel_path       TEXT NOT NULL,          -- e.g. notes/2026/2026-12-22-1830-tg512.md
    kind           TEXT NOT NULL CHECK (kind IN ('text','link','forward')),
    preview        TEXT NOT NULL,
    captured_at    TEXT NOT NULL,          -- ISO-8601 +08:00
    deleted_at     TEXT                    -- NULL while present
);

CREATE TABLE IF NOT EXISTS active_quiz (
    id               INTEGER PRIMARY KEY CHECK (id = 1),  -- single active quiz
    quiz_message_id  INTEGER NOT NULL,
    question         TEXT NOT NULL,
    expected_answer  TEXT NOT NULL,
    sources          TEXT NOT NULL,        -- JSON list
    created_at       TEXT NOT NULL,
    answered_at      TEXT
);

CREATE TABLE IF NOT EXISTS study_history (
    memory_id   TEXT PRIMARY KEY,
    bank_id     TEXT NOT NULL,
    used_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_state (
    check_key     TEXT PRIMARY KEY,        -- e.g. 'hindsight_health', 'bridge_error:notes'
    fingerprint   TEXT NOT NULL,           -- hash of current failure details
    is_failing    INTEGER NOT NULL,
    last_sent_at  TEXT,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS key_cooldowns (
    key_index       INTEGER PRIMARY KEY,
    cooldown_until  REAL NOT NULL,
    reason          TEXT NOT NULL
);
```

`key_cooldowns` is optional persistence. In-memory cooldowns are sufficient for MVP.

## Module 1: Quick Capture

### Flow

```mermaid
sequenceDiagram
  participant A as The user (Telegram)
  participant B as Bot
  participant F as notes/
  participant D as gerbang-drive
  participant H as Hindsight
  A->>B: text / link / forward
  B->>B: allowlist gate, idempotency check (captured_messages)
  B->>F: write .tmp file, fsync, os.replace -> YYYY/....md
  B->>B: INSERT captured_messages
  B-->>A: ✅ Tersimpan: notes/... [Hapus]
  D->>F: detects new file (debounce + scan)
  D->>H: retain document drive:notes/...
```

### Classification

- `kind = forward` if `message.forward_origin` (or legacy `forward_date`) is set.
- Else `kind = link` if the text contains a URL (`message.entities` contains `url`/`text_link`, or a regex match).
- Else `kind = text`.

The text is `message.text` or `message.caption`.

### Filename and Content

- Message date `message.date` (UTC) is converted to `Asia/Makassar`.
- Relative path: `YYYY/YYYY-MM-DD-HHMM-tg<message_id>.md`.
- File content:

```markdown
---
source: telegram
tg_message_id: 512
captured_at: 2026-12-22T18:30:05+08:00
kind: link
tags: [telegram, capture]
---

<raw message text, unchanged>
```

Frontmatter values are serialized safely (integers unquoted, timestamps quoted if needed). The body is written exactly as received, followed by a trailing newline.

### Atomic Write

1. Ensure `/data/notes/YYYY/` exists (created with safe-path checks; reject if it is a symlink).
2. Write to `/data/notes/YYYY/.<final-name>.<random>.tmp` with `O_CREAT|O_EXCL|O_WRONLY|O_NOFOLLOW`.
3. `flush()` and `os.fsync(fd)`.
4. `os.replace(tmp, final)`, which is atomic within the same filesystem.
5. On any error, remove the temp file and do not insert into `captured_messages`.

Hidden dot-files are ignored by gerbang-drive's visible-path rules, so a temp file is never ingested.

### Idempotency

- Before writing, `SELECT 1 FROM captured_messages WHERE tg_message_id = ?`. If present, skip writing. If the original confirmation was lost, optionally re-send `Sudah tersimpan sebelumnya: notes/...`.
- Use `drop_pending_updates=False` so messages sent while the bot was down are captured. Idempotency makes replays safe.

### Delete / Undo / Last

- **Hapus** callback data: `del:<tg_message_id>`. The bot resolves the path from `captured_messages`, never from callback text paths.
- Deletion: safe-path check, `os.unlink` if the file exists and is a regular file, then set `deleted_at`.
- `/undo`: pick the latest row with `deleted_at IS NULL` ordered by `captured_at`, then `tg_message_id`, and delete it.
- `/last`: latest 5 rows with `deleted_at IS NULL`.
- gerbang-drive then marks the row `deleting` and removes `drive:notes/...` from bank `notes`.

### Replies (Indonesian)

| Situation | Reply |
|---|---|
| Saved | `✅ Tersimpan: notes/2026/2026-12-22-1830-tg512.md` + button `Hapus` |
| Deleted via button | `🗑️ Dihapus: notes/2026/2026-12-22-1830-tg512.md` |
| `/undo` success | `↩️ Catatan terakhir dihapus: notes/...` |
| Nothing to undo | `Belum ada catatan yang bisa dihapus.` |
| `/last` empty | `Belum ada catatan tersimpan.` |
| Unsupported message | `Jenis pesan ini belum didukung di versi ini. Kirim teks, link, atau forward ya.` |
| Write failure | `⚠️ Gagal menyimpan catatan. Coba kirim lagi sebentar lagi ya.` |

## Module 2: OpenRouter AI Router

### Interface

```python
class OpenRouterRouter:
    async def chat(self, messages: list[dict[str, str]], *, temperature: float = 0.3,
                   max_tokens: int = 800) -> ChatResult: ...
    def status(self) -> RouterStatus: ...  # models, key counts, last success; no keys

class ChatResult:
    text: str
    model: str
    key_index: int
```

### Rotation and Fallback Algorithm

```
for model in OPENROUTER_MODELS:                  # ordered chain
    for key in healthy_keys_round_robin():       # skip keys in cooldown
        try:
            POST {OPENROUTER_BASE_URL}/chat/completions
                 headers: Authorization: Bearer <key>, Content-Type: application/json
                 json: {"model": model, "messages": messages, ...}
                 timeout: OPENROUTER_TIMEOUT_SECONDS
            200 -> record last success, advance round-robin cursor, return
            401/402 -> cooldown key for OPENROUTER_COOLDOWN_AUTH_SECONDS; next key
            429 -> cooldown key for max(OPENROUTER_COOLDOWN_RATE_LIMIT_SECONDS, Retry-After); next key
            5xx / timeout / network -> short cooldown (rate-limit value); next key
            404 / 400 (model unavailable/invalid) -> model-level failure; break to next model
        ...
    if no healthy keys remain -> next model
raise AIUnavailable
```

- Round-robin cursor: start at `(last_index + 1) % n` for each new call, so load spreads across keys.
- If all keys are cooling down, the router MAY try the key whose cooldown ends first once, or fail fast with `AIUnavailable`. MVP fails fast.
- A `200` response with an empty or malformed `choices` is treated as a model-level failure and moves to the next model.
- Optional headers `HTTP-Referer` and `X-Title: gerbang-bot` MAY be sent for OpenRouter attribution.

### `/model`

Reply example:

```
🤖 OpenRouter
Model (urutan fallback):
1. <primary>
2. <fallback-1>
3. <fallback-2>
Key sehat: 2/3
Terakhir sukses: <model>
```

## Module 3: Memory Q&A and Study Loop

### Read-Only Hindsight Client

```python
class HindsightReader:
    async def health(self) -> bool: ...
    async def recall(self, bank_id: str, query: str, max_tokens: int = 2048) -> list[Fact]: ...
    async def list_memories(self, bank_id: str, limit: int, offset: int) -> list[Fact]: ...
    async def operations(self, bank_id: str, status: str | None = None, limit: int = 100) -> list[Operation]: ...
```

- Every bank-scoped method calls `assert_bank_allowed(bank_id)`, which raises if the bank is `personal` or not in `HINDSIGHT_READ_BANKS`.
- The class has no method that performs POST retain, DELETE or PATCH. `recall` is a POST but is a read operation.

### `/ask`

1. Parse `/ask [#bank] <question>`. Without `#bank`, use `notes` and `courses` (intersected with the allowlist).
2. Call `recall` per bank in parallel and merge results, keeping the top ~12 by order.
3. If there are no results, reply `Aku nggak nemu apa-apa soal itu di catatanmu.`
4. Build the prompt:
   - System: *"Kamu asisten pribadi pengguna. Jawab dalam bahasa Indonesia santai dan singkat. Jawab HANYA berdasarkan fakta yang diberikan. Jika fakta tidak cukup, katakan tidak ditemukan. Di akhir, sebutkan sumber (bank · dokumen)."*
   - User: the question plus numbered facts, each with `[bank · document_id]`.
5. Send through the router and reply with the answer. If the model omitted sources, append a `Sumber:` line built from the recalled `document_id`s.

### Study Refresher

1. Load a candidate pool from `courses` with `list_memories(limit=100, offset=random)`, or several `recall` calls with broad queries such as topic names. `list_memories` is preferred because it needs no embedding search.
2. Exclude IDs present in `study_history` within the last N days. If fewer than 4 remain, reset history for the bank.
3. Pick about 6 candidate facts and send them to the router with a prompt asking for JSON:

```json
{"concepts": [{"title": "...", "summary": "..."}],
 "quiz": {"question": "...", "expected_answer": "..."}}
```

4. Parse the JSON. On parse failure, retry once, then fall back to a plain formatted message without a stored quiz.
5. Render:

```
📚 Refresher pagi — Selasa, 23 Des 2026

1. <Konsep 1> — <ringkasan singkat>
2. <Konsep 2> — <ringkasan singkat>
3. <Konsep 3> — <ringkasan singkat>

❓ Kuis cepat: <pertanyaan>
Balas pesan ini atau ketik /jawab <jawabanmu>.
```

6. Store `active_quiz` with the Telegram message ID of the sent message, and insert the used memory IDs into `study_history`.

### `/quiz`

Same as the refresher, but only the quiz part is generated and sent.

### Answer Grading

- An answer is a reply whose `reply_to_message.message_id == active_quiz.quiz_message_id`, or `/jawab <answer>` while a quiz is active and unanswered.
- Prompt: question, expected answer, the user's answer. Ask for a short Indonesian verdict (`Benar`, `Sebagian benar`, `Belum tepat`), a 2–3 sentence explanation, and the source.
- Set `answered_at`. Later answers to the same quiz are still graded, with a note that it was already answered.

## Module 4: Pipeline Monitor, `/status` and Morning Brief (Non-LLM)

### Read-Only `bridge.db` Access

`bridge.db` uses WAL. A read-only bind mount cannot create the `-shm`/`-wal` files, so plain `mode=ro` may fail with `unable to open database file`. Strategy:

1. Try `sqlite3.connect("file:/data/drive-mcp-state/bridge.db?mode=ro", uri=True)`.
2. If that fails because the mount is read-only, open with `file:...?mode=ro&immutable=1`. This reads the main DB file without WAL, so very recent changes may lag until the next checkpoint. This is acceptable for a monitor that runs a few times per day.
3. Set `PRAGMA query_only=ON` and never execute writes.
4. Mounting the **directory** read-only instead of the single file is also acceptable if the deployment prefers it. The design keeps the file mount from the requirements.

Queries:

```sql
-- counts by bank and status
SELECT bank_id, status, COUNT(*) FROM files
WHERE bank_id IN ('courses','notes') GROUP BY bank_id, status;

-- stuck pending
SELECT rel_path, bank_id, COALESCE(queued_at, updated_at) AS since FROM files
WHERE bank_id IN ('courses','notes') AND status = 'pending'
  AND COALESCE(queued_at, updated_at) < :now_epoch - :stuck_seconds;

-- failed
SELECT rel_path, bank_id, attempts, last_error FROM files
WHERE bank_id IN ('courses','notes') AND status = 'error';
```

`last_error` is truncated and passed through the secret-redaction filter before being shown.

### Health Check Flow

```mermaid
flowchart TD
  S[Scheduled run] --> H1[GET Hindsight /health]
  S --> H2[GET Drive-MCP /health]
  S --> B[bridge.db: error + stuck pending]
  S --> O[Hindsight operations: failed + stuck pending/processing]
  H1 & H2 & B & O --> E{Any failure?}
  E -- no --> R{Was failing before?}
  R -- yes --> REC[Send one recovery message]
  R -- no --> Q[Stay silent]
  E -- yes --> D{Same fingerprint within cooldown?}
  D -- yes --> Q
  D -- no --> A[Send alert]
```

- Each check produces a result with `check_key`, `ok`, and `details`. The fingerprint is a hash of the sorted failing item identifiers (service name, `rel_path`, operation `id`).
- Hindsight operations: for each bank, fetch `status=failed`, `status=pending` and `status=processing` (limit 100). Pending/processing items are stuck if `created_at` (or `updated_at`) is older than `INGEST_STUCK_MINUTES`. Timestamps are ISO-8601 and may be UTC (`Z`), so they are parsed with timezone awareness.
- State is stored in `alert_state`.
- Note: `/health` only shows that the service is up. Extraction failures (LLM timeout, provider out of credit, embedding quota) appear as `failed` operations or `bridge.db` `error` rows, which is why both are checked.

Alert example:

```
🚨 Pipeline memori bermasalah (19:00 WITA)
• Hindsight: OK
• Drive-MCP: OK
• notes: 1 gagal (error) — notes/2026/2026-12-22-1830-tg512.md
• courses: 2 operasi Hindsight failed
Ketik /status untuk detail.
```

### `/status`

```
📊 Status — 22 Des 2026, 18:30 WITA
Catatan hari ini: 4 (dihapus: 1)
Hindsight: ✅ OK
Drive-MCP: ✅ OK
Ingest notes: pending 0 · macet 0 · gagal 0
Ingest courses: pending 1 · macet 0 · gagal 2
OpenRouter: 2/3 key sehat · terakhir <model>
```

### Morning Brief

- Runs Mon–Fri at `MORNING_BRIEF_TIME` when enabled.
- Content: captures yesterday, captures today so far, ingest warnings if any, and optionally GitHub open PRs.
- GitHub: `GET https://api.github.com/repos/{owner}/{repo}/pulls?state=open&per_page=20` with `Authorization: Bearer <GITHUB_TOKEN>` and `Accept: application/vnd.github+json`. Read-only.

```
☀️ Selamat pagi, Budi! (07:45 WITA)
Catatan kemarin: 6 · hari ini: 0
Pipeline: ✅ normal
PR terbuka:
• example-org/project-x: 2 (#14 ..., #15 ...)
```

## Scheduling

| Job | Trigger | Default | Toggle |
|---|---|---|---|
| Study refresher | `CronTrigger(day_of_week="mon-fri", hour, minute)` | 08:00 WITA | `STUDY_REFRESHER_ENABLED` |
| Health monitor | `CronTrigger.from_crontab(HEALTHCHECK_CRON)` | 09:00, 14:00, 19:00 WITA Mon–Fri | `HEALTHCHECK_ENABLED` |
| Morning brief | `CronTrigger(day_of_week="mon-fri", hour, minute)` | 07:45 WITA | `MORNING_BRIEF_ENABLED` |

All jobs use `coalesce=True`, `max_instances=1` and `misfire_grace_time=900`. The scheduler starts in `post_init` and shuts down in `post_shutdown`.

## Handler Routing

| Update | Handler |
|---|---|
| any (group -1) | allowlist gate |
| `/start`, `/help` | help text |
| `/last`, `/undo` | capture handlers |
| callback `del:<id>` | delete capture |
| `/ask` | memory Q&A |
| `/refresher`, `/quiz`, `/jawab` | study |
| reply to active quiz message | study grading |
| `/status` | status |
| `/model` | router status |
| other `/command` | unknown command reply |
| text / caption, not a command, not a quiz reply | Quick Capture |
| other non-text | unsupported message reply |

Order matters: the quiz-reply check runs before capture, so an answer to a quiz is not saved as a note.

## Deployment (Docker Compose on Coolify)

```dockerfile
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Asia/Makassar
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN mkdir -p /state && chown 1000:1000 /state
USER 1000:1000
CMD ["python", "-m", "app.main"]
```

```yaml
services:
  gerbang-bot:
    build: .
    restart: unless-stopped
    user: "1000:1000"
    mem_limit: 150m
    read_only: true
    tmpfs:
      - /tmp:size=16m
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    env_file:
      - .env
    environment:
      TZ: Asia/Makassar
    volumes:
      - /data/coolify/services/<service-uuid>/data/notes:/data/notes
      - ${DRIVE_MCP_STATE_HOST_PATH:-/data/drive-mcp/state}/bridge.db:/data/drive-mcp-state/bridge.db:ro
      - ./state:/state
    networks:
      - gerbang-net   # Hindsight internal network (same as gerbang-drive)
      - coolify

networks:
  gerbang-net:
    external: true
  coolify:
    external: true
```

Notes:

- No `ports:`, no Traefik labels, no domain.
- Exactly one replica.
- Host folders must be writable by uid 1000: `chown -R 1000:1000 ./state` and make sure `notes` is writable by uid 1000 (FileBrowser normally runs as uid 1000 too).
- The gerbang-drive container name used in `DRIVE_MCP_HEALTH_URL` must be checked on the VPS (`docker ps`). If it is not reachable by name, use its internal URL on the shared network.

## Error Handling Summary

| Failure | Behavior |
|---|---|
| Missing/invalid `TELEGRAM_ALLOWED_USER_ID` | Exit at startup, non-zero |
| Update from another user | Silent drop |
| Disk write error | Indonesian error reply, no DB record |
| Hindsight down | `/ask`, study: `⚠️ Hindsight lagi nggak bisa diakses.`; monitor: alert |
| All OpenRouter keys/models fail | `😵 AI lagi nggak bisa dihubungi sekarang. Coba lagi beberapa menit ya.` |
| `bridge.db` unreadable | Monitor reports it; `/status` shows `tidak terbaca` |
| Telegram 409 Conflict | Log "another instance may be running", back off |
| Unhandled handler exception | Log, reply `⚠️ Ada error internal. Coba lagi ya.` |

## Testing Strategy

- **Unit tests (pytest, pytest-asyncio):**
  - Config validation, including refusal to start without a valid allowed user ID.
  - `safe_path` traversal and symlink rejection.
  - Filename and frontmatter generation with WITA conversion.
  - Atomic write and idempotency.
  - Delete/undo/last.
  - Router rotation, cooldown and fallback using `httpx.MockTransport`.
  - Bank allowlist, including `personal` refusal.
  - `bridge.db` read-only queries against a fixture DB with the real schema.
  - Alert dedupe and recovery transitions.
  - Quiz answer routing.
- **Secret hygiene test:** capture logs during router failures and assert that no key appears.
- **Manual deployment checks:** send a note → file visible in FileBrowser → row `synced` in `bridge.db` → document in bank `notes`. Tap **Hapus** → file gone → document removed. Send from another account → no reply.

## Phase 2 (Out of MVP Scope)

- **Voice notes:** download `.ogg` (≤ 20 MB) through the Telegram Bot API, send it to a cloud transcription API with a technical glossary prompt, and save the raw transcript with `kind: voice`. No local Whisper.
- **Hashtag routing:** route captures prefixed with an allowlisted hashtag (for example `#app-alpha`) to `projects/<bank>/`. This needs a separate, reviewed writable mount and must never target `personal`.
