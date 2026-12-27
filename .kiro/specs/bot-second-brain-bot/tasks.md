# Implementation Plan: gerbang-bot

## Overview

Repository: `AnggaPuspa/gerbang` (new, standalone). Do **not** modify `gerbang-drive`.

This plan builds the MVP Telegram bot in dependency order: scaffold and config first, then the state store and security primitives, then the features (Quick Capture, delete/undo, AI router, read-only Hindsight, `/ask`, study refresher and quiz, pipeline monitor, `/status` and morning brief), then wiring, a local checkpoint, and Coolify deployment. Phase 2 tasks follow after about one week of MVP use.

## Tasks

### MVP

- [x] 1. Scaffold the repository and container setup
  - [x] 1.1 Create the project skeleton
    - Create `app/` with the package layout from `design.md` (`main.py`, `config.py`, `security.py`, `store.py`, `texts.py`, `capture/`, `ai/`, `memory/`, `study/`, `monitor/`), plus `tests/`.
    - Add `requirements.txt`: `python-telegram-bot>=21,<23`, `APScheduler>=3.10,<4`, `httpx`, `tzdata`; dev extras `pytest`, `pytest-asyncio`.
    - Add `.gitignore` (`.env`, `state/`, `__pycache__/`, `.venv/`) and `.dockerignore`.
    - _Requirements: 1.1, 1.2_
  - [x] 1.2 Add Dockerfile and docker-compose.yml
    - `Dockerfile` based on `python:3.12-slim`, `TZ=Asia/Makassar`, runs as `USER 1000:1000`, entrypoint `python -m app.main`.
    - `docker-compose.yml`: `user: "1000:1000"`, `mem_limit: 150m`, `read_only: true`, `tmpfs: /tmp`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `restart: unless-stopped`, one replica, no `ports`, no Traefik labels.
    - Volumes: `/data/coolify/services/<service-uuid>/data/notes:/data/notes`, `${DRIVE_MCP_STATE_HOST_PATH:-/data/drive-mcp/state}/bridge.db:/data/drive-mcp-state/bridge.db:ro`, `./state:/state`.
    - External networks `gerbang-net` and `coolify`.
    - _Requirements: 1.3, 1.6, 1.7, 1.8, 2.6, 3.1, 3.2, 3.3_
  - [x] 1.3 Add `.env.example` and README skeleton
    - List every variable from the requirements table with placeholders or defaults and no real secrets.
    - _Requirements: 1.9_

- [x] 2. Configuration, logging and secret redaction
  - [x] 2.1 Implement `Settings` in `app/config.py`
    - Parse and validate all env vars; comma lists for `OPENROUTER_API_KEYS`, `OPENROUTER_MODELS`, `HINDSIGHT_READ_BANKS`, `GITHUB_REPOS`.
    - Require `TELEGRAM_BOT_TOKEN`; require `TELEGRAM_ALLOWED_USER_ID` to be a positive integer, otherwise exit non-zero naming the variable without its value.
    - Remove `personal` from `HINDSIGHT_READ_BANKS`; redact secrets in `repr`.
    - _Requirements: 1.10, 2.1, 2.2, 7.4, 7.5_
  - [x] 2.2 Configure logging with a redaction filter
    - stdout logging at `LOG_LEVEL`; filter replaces bot token, OpenRouter keys, Hindsight key and GitHub token with `[REDACTED]`; keep `httpx`/`httpcore` below INFO.
    - _Requirements: 3.6, 14.2_
  - [x] 2.3 Unit tests for config validation and redaction
    - Missing/invalid allowed user ID, list parsing, `personal` removal, secrets absent from logs.
    - _Requirements: 2.2, 3.6_

- [x] 3. Bot state store (`state/bot.db`)
  - [x] 3.1 Implement `app/store.py`
    - Create tables idempotently: `captured_messages`, `active_quiz`, `study_history`, `alert_state`, optional `key_cooldowns`; WAL mode; `user_version=1`.
    - Provide typed helpers for captures (insert, exists, latest, last N, mark deleted, counts per WITA day).
    - _Requirements: 1.6, 4.7, 14.5_
  - [x] 3.2 Unit tests for store helpers
    - _Requirements: 4.7_

- [x] 4. Security gate and path safety
  - [x] 4.1 Implement the allowlist gate
    - Register a `TypeHandler(Update, gate)` in group `-1`; silently drop updates whose `effective_user` is missing or not `TELEGRAM_ALLOWED_USER_ID`, using `ApplicationHandlerStop`.
    - _Requirements: 2.3, 2.4, 2.5_
  - [x] 4.2 Implement `safe_path` in `app/security.py`
    - Reject absolute paths, `..`, NUL and backslashes; verify containment after `realpath`; reject symlinks on every existing component; open with `O_NOFOLLOW`.
    - _Requirements: 3.4, 3.5, 5.7_
  - [x] 4.3 Unit tests for gate and path safety
    - Other user IDs produce no reply; traversal and symlink attempts are rejected.
    - _Requirements: 2.3, 3.5_

- [x] 5. Quick Capture
  - [x] 5.1 Implement filename, classification and frontmatter in `app/capture/writer.py`
    - Convert `message.date` to WITA; build `YYYY/YYYY-MM-DD-HHMM-tg<message_id>.md`.
    - Classify `forward` > `link` > `text`; build YAML frontmatter (`source`, `tg_message_id`, `captured_at` with `+08:00`, `kind`, `tags: [telegram, capture]`) and append raw text unchanged.
    - _Requirements: 3.4, 4.1, 4.2, 4.5, 4.6_
  - [x] 5.2 Implement atomic write
    - Create the year folder safely; write hidden temp file in the same directory with `O_EXCL|O_NOFOLLOW`; `fsync`; `os.replace`; clean up temp on error.
    - _Requirements: 4.4_
  - [x] 5.3 Implement capture handler with idempotency
    - Handle text/caption messages that are not commands and not quiz answers; skip if `tg_message_id` already exists; insert into `captured_messages` only after a successful write.
    - Reply `✅ Tersimpan: notes/...` with inline button **Hapus** (`del:<tg_message_id>`).
    - Reply with the unsupported-message text for non-text messages; reply with the write-failure text on errors.
    - Never call an LLM or a Hindsight write endpoint.
    - _Requirements: 4.1, 4.3, 4.7, 4.8, 4.9, 4.10, 8.8_
  - [x] 5.4 Unit tests for capture
    - Filename/WITA conversion, classification, frontmatter, raw body preserved, atomicity on failure, duplicate `message_id` not written twice.
    - _Requirements: 4.1–4.9_

- [x] 6. Delete, undo and last captures
  - [x] 6.1 Implement safe delete and the **Hapus** callback
    - Resolve path from `captured_messages`; safe-path check; unlink regular file; set `deleted_at`; edit message to `🗑️ Dihapus: notes/...`; handle already-missing files gracefully.
    - _Requirements: 5.1, 5.2, 5.6, 5.7_
  - [x] 6.2 Implement `/undo` and `/last`
    - `/undo` deletes the latest non-deleted capture or replies `Belum ada catatan yang bisa dihapus.`
    - `/last` lists up to 5 recent non-deleted captures with WITA time, path and preview.
    - _Requirements: 5.3, 5.4, 5.5_
  - [x] 6.3 Unit tests for delete/undo/last
    - _Requirements: 5.1–5.7_

- [x] 7. OpenRouter AI Router
  - [x] 7.1 Implement `app/ai/openrouter.py`
    - `httpx.AsyncClient` POST to `{OPENROUTER_BASE_URL}/chat/completions` with per-request timeout `OPENROUTER_TIMEOUT_SECONDS` (default 30).
    - Round-robin over healthy keys; cooldown on `401`/`402` (`OPENROUTER_COOLDOWN_AUTH_SECONDS`, default 900), `429` (max of `OPENROUTER_COOLDOWN_RATE_LIMIT_SECONDS`, default 60, and `Retry-After`), `5xx`/timeout/network (rate-limit cooldown).
    - Move to the next model in `OPENROUTER_MODELS` when keys are exhausted for a model, on model-level `400`/`404`, or on empty/malformed `choices`.
    - Raise `AIUnavailable` when everything fails; raise/return a distinct "not configured" state when keys or models are empty.
    - Identify keys only as `key#<index>` (+ last 4 chars at most).
    - _Requirements: 6.1–6.12, 6.14_
  - [x] 7.2 Implement `/model`
    - Show model chain order, healthy/total key count and last successful model; never print keys.
    - _Requirements: 6.13_
  - [x] 7.3 Unit tests for the router with `httpx.MockTransport`
    - Round-robin order, each failure class and cooldown, `Retry-After`, model fallback, total failure, and no key in logs or `/model` output.
    - _Requirements: 6.4–6.13_

- [x] 8. Read-only Hindsight client
  - [x] 8.1 Implement `app/memory/hindsight.py`
    - Methods only for `GET /health`, `POST /v1/default/banks/{bank}/memories/recall`, `GET .../memories/list`, `GET .../operations`; bearer auth from `HINDSIGHT_API_TENANT_API_KEY`.
    - `assert_bank_allowed` refuses `personal` and any bank outside `HINDSIGHT_READ_BANKS`.
    - No retain/delete/update/retry methods exist in the class.
    - _Requirements: 7.1–7.5_
  - [x] 8.2 Unit tests for allowlist and read-only surface
    - `personal` refused; unknown bank refused; verify no mutating endpoints are referenced.
    - _Requirements: 7.2, 7.3, 7.5_

- [x] 9. Memory Q&A (`/ask`)
  - [x] 9.1 Implement `/ask`
    - Parse `/ask [#bank] <question>`; default banks `notes` + `courses`; usage help when empty; `Bank itu nggak bisa diakses dari bot ini.` for disallowed banks.
    - Recall per bank, merge, and if empty reply `Aku nggak nemu apa-apa soal itu di catatanmu.`
    - Prompt the router to answer concisely in Indonesian, grounded only in the facts, with sources `bank · document_id`; append `Sumber:` if missing.
    - Reply `⚠️ Hindsight lagi nggak bisa diakses.` on Hindsight errors and the AI-unavailable text on router failure.
    - _Requirements: 7.6, 8.1–8.7_
  - [x] 9.2 Unit tests for `/ask` parsing and grounding
    - _Requirements: 8.1–8.6_

- [x] 10. Study refresher and interactive quiz
  - [x] 10.1 Implement concept selection with rotation
    - Load candidates from bank `courses` (`memories/list`), exclude recently used IDs from `study_history`, reset when the pool is exhausted.
    - _Requirements: 9.3_
  - [x] 10.2 Implement `/refresher` and `/quiz`
    - Ask the router for JSON with 3 concepts + 1 quiz (question + expected answer); retry once on parse failure.
    - Send the Indonesian refresher with the answer hidden; store `active_quiz` with the sent message ID; record used IDs.
    - `/quiz` sends only the quiz question.
    - Reply `Belum ada materi di bank courses buat direview.` when no material exists.
    - _Requirements: 9.2, 9.4, 9.5, 9.8, 9.9_
  - [x] 10.3 Implement answer grading
    - Treat a reply to the active quiz message, or `/jawab <answer>`, as an answer; route it before capture.
    - Grade with the router and reply with a short Indonesian verdict and explanation; `/jawab` without an active quiz replies `Belum ada kuis aktif. Ketik /quiz buat mulai.`
    - _Requirements: 9.6, 9.7_
  - [x] 10.4 Unit tests for study rotation, quiz state and answer routing
    - _Requirements: 9.3, 9.5–9.7_

- [x] 11. Pipeline monitor (non-LLM)
  - [x] 11.1 Implement read-only `bridge.db` reader in `app/monitor/bridge.py`
    - Open with `mode=ro`; fall back to `mode=ro&immutable=1` if the read-only mount prevents WAL access; `PRAGMA query_only=ON`.
    - Count by `bank_id`/`status` for `courses` and `notes`; `error` = failed; `pending` older than `INGEST_STUCK_MINUTES` (from `queued_at`, fallback `updated_at`) = stuck.
    - Report unreadable DB as a monitor problem.
    - _Requirements: 3.3, 10.3, 10.4, 10.10_
  - [x] 11.2 Implement health checks
    - `GET /health` on Hindsight and `DRIVE_MCP_HEALTH_URL`, expecting 200.
    - Hindsight operations for `courses` and `notes`: `failed`, and `pending`/`processing` older than `INGEST_STUCK_MINUTES`, parsing timestamps with timezone.
    - No LLM calls.
    - _Requirements: 10.1, 10.2, 10.5_
  - [x] 11.3 Implement alert dedupe, silence and recovery
    - Stay silent when healthy; alert on failure or healthy→unhealthy transition; suppress the same fingerprint within `ALERT_COOLDOWN_MINUTES`; send immediately when the fingerprint changes; send one recovery message on failing→healthy.
    - Persist state in `alert_state`.
    - _Requirements: 10.6–10.9_
  - [x] 11.4 Unit tests for bridge queries and alert state machine
    - Fixture `bridge.db` with the real schema; healthy silence, new failure, repeated failure within cooldown, changed failure, recovery.
    - _Requirements: 10.3–10.9_

- [x] 12. `/status` and morning brief (non-LLM)
  - [x] 12.1 Implement `/status`
    - Today's captures and deletions (WITA), Hindsight and Drive-MCP health, pending/stuck/failed counts per bank, OpenRouter healthy key count and last model; mark failed sources `tidak terbaca`.
    - _Requirements: 11.1–11.3_
  - [x] 12.2 Implement the morning brief
    - Enabled by `MORNING_BRIEF_ENABLED`; captures yesterday/today, ingest warning if any, under ~15 lines.
    - Optional GitHub open PR summary per repo when `GITHUB_TOKEN` and `GITHUB_REPOS` are set (read-only GET); mark GitHub unavailable on error.
    - _Requirements: 12.1–12.5_
  - [x] 12.3 Unit tests for status and brief formatting
    - _Requirements: 11.1, 12.2, 12.3_

- [x] 13. Application wiring and scheduler
  - [x] 13.1 Implement `app/main.py`
    - Validate config (exit on invalid allowed user ID), init store, build router and clients.
    - Register handlers in the order from `design.md`: gate, help, capture commands, callbacks, `/ask`, study, quiz reply, `/status`, `/model`, unknown command, capture, unsupported.
    - Implement `/start`/`/help` and the unknown-command reply.
    - Run `run_polling(drop_pending_updates=False)`; handle `409 Conflict` with logged backoff.
    - Global error handler logs and replies `⚠️ Ada error internal. Coba lagi ya.`
    - _Requirements: 1.3, 2.2, 2.7, 13.1, 13.2, 14.3_
  - [x] 13.2 Wire APScheduler jobs
    - `AsyncIOScheduler(timezone="Asia/Makassar")`; study refresher Mon–Fri at `STUDY_REFRESHER_TIME`; health monitor from `HEALTHCHECK_CRON`; morning brief Mon–Fri at `MORNING_BRIEF_TIME` when enabled; `coalesce=True`, `max_instances=1`, `misfire_grace_time=900`.
    - Scheduled refresher logs and skips on AI failure without crashing.
    - _Requirements: 1.4, 9.1, 9.10, 10.1, 12.1, 14.4_

- [x] 14. Checkpoint — tests and local run
  - Run the full test suite; build the image; run locally with a test bot token and a local `notes` folder; confirm the container stays under 150 MiB. Ensure all tests pass, and ask the user if questions arise.
  - _Requirements: 14.1_

- [ ] 15. Documentation and Coolify deployment
  - [x] 15.1 Finish README
    - BotFather setup, finding the numeric user ID, env vars, creating `notes/` if missing, `chown -R 1000:1000 ./state`, locating gerbang-drive's `state/bridge.db` on the host and setting `DRIVE_MCP_STATE_HOST_PATH`, checking container names for `DRIVE_MCP_HEALTH_URL`, warning not to send secrets to the bot, command list.
    - _Requirements: 1.9, 3.3, 3.8_
  - [ ] 15.2 Deploy on Coolify and verify end to end
    - Deploy as a Docker Compose app with no domain; confirm a single running instance.
    - Send a text, a link and a forward → files appear in FileBrowser under `notes/YYYY/` → rows become `synced` in `bridge.db` → documents appear in bank `notes`.
    - Tap **Hapus** and use `/undo` → file removed → document removed from Hindsight.
    - Test `/last`, `/ask`, `/refresher`, `/quiz` + reply, `/status`, `/model`.
    - Message from another Telegram account → no reply.
    - Force a monitor failure in a safe way (for example a wrong `DRIVE_MCP_HEALTH_URL`) → one alert; restore → one recovery message; healthy runs stay silent.
    - Confirm logs contain no secrets and `gerbang-drive` was not changed.
    - _Requirements: 1.1, 2.3, 2.6, 3.6, 4.10, 5.2, 10.6–10.9_

### Phase 2 (after about one week of MVP use)

- [ ] 16. **Phase 2** — Voice note capture
  - Accept voice notes (`.ogg`, ≤ 20 MB), download via the Telegram Bot API, transcribe with a cloud transcription API using a technical glossary prompt, and save the raw transcript to `notes/` with `kind: voice`. No local Whisper on the VPS. No LLM rewriting.
  - _Requirements: 15.1_

- [ ] 17. **Phase 2** — Hashtag routing
  - Route captures prefixed with an allowlisted hashtag (for example `#app-alpha`) to `projects/<bank>/` only if allowlisted; requires a separately reviewed writable mount change; never targets `personal`.
  - _Requirements: 15.2, 15.3_

## Notes

Conventions for every task:

- Python 3.12, type hints, small modules as laid out in `design.md`.
- All user-facing Telegram text lives in `app/texts.py`, is casual warm Indonesian, and shows times in WITA (`Asia/Makassar`).
- Never log secrets. Tests use fake keys only.
- Each task lists the requirements it satisfies as `_Requirements: ..._`.
- Tasks marked `*` are optional test tasks.
- Tasks marked **Phase 2** are out of MVP scope and must not be started until the MVP has been used for about one week.

## Task Dependency Graph

Each wave depends only on tasks in earlier waves. Tasks in the same wave can run in parallel.

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "1.3", "2.1", "3.1", "4.2"] },
    { "id": 2, "tasks": ["2.2", "3.2", "4.1", "5.1", "8.1", "11.1"] },
    { "id": 3, "tasks": ["2.3", "4.3", "5.2", "7.1", "8.2", "10.1", "11.2"] },
    { "id": 4, "tasks": ["5.3", "7.2", "9.1", "10.2", "11.3", "12.1"] },
    { "id": 5, "tasks": ["5.4", "6.1", "7.3", "9.2", "10.3", "11.4", "12.2"] },
    { "id": 6, "tasks": ["6.2", "10.4", "12.3"] },
    { "id": 7, "tasks": ["6.3", "13.1"] },
    { "id": 8, "tasks": ["13.2"] },
    { "id": 9, "tasks": ["14"] },
    { "id": 10, "tasks": ["15.1"] },
    { "id": 11, "tasks": ["15.2"] },
    { "id": 12, "tasks": ["16", "17"] }
  ]
}
```
