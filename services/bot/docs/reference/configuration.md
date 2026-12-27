# Configuration reference

Every environment variable of the bot, grouped by feature. Derived from `app/config.py`, `app/lms/config.py`, `app/media/config.py`, `.env.example` and `docker-compose.yml`. A row that names several variables (for example `LMS_QUIET_START` / `LMS_QUIET_END`) sets all of them.

Copy `.env.example` to `.env` and fill in values. Missing or invalid required variables make the bot exit at startup with a log line naming the variable (the value is never printed).

## Core and Telegram

Required to start the bot. Missing or invalid required variables make it exit at startup with a log line naming the variable.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes | none | Bot token from @BotFather |
| `TELEGRAM_ALLOWED_USER_ID` | yes | none | Your numeric Telegram user ID |
| `GERBANG_TIMEZONE` | no | `UTC` | IANA zone for schedules, quiet hours, note dates and shown times. `TIMEZONE` and `TZ` are accepted as fallbacks. Invalid values stop the bot at start |
| `GERBANG_LANG` | no | `en` | Language of bot messages and LLM prompts: `en` or `id`. Unknown values fall back to `en` with a warning. See docs/i18n.md for what is translated |
| `GERBANG_BANK_PROFILE` / `GERBANG_BANK_NOTES` / `GERBANG_BANK_COURSES` | no | `profile` / `notes` / `courses` | Bank and top-level folder names. Keep them identical in gerbang-drive and gerbang-gateway |
| `GERBANG_COURSE_LABEL_PRESET` | no | empty | Course label cleanup. Empty is generic. `id` also strips Indonesian labels (Kelas A, PAGI, SORE) |
| `AI_ENABLED` | no | auto | Unset or `auto`: agent on when a provider has a key and a model. `true`: refuse to start with no provider. `false`: agent off |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` / `LLM_VISION` | no | empty / empty / empty / `false` | Generic OpenAI-compatible provider (preset `llm`, first in `AGENT_PROVIDER_ORDER`). `LLM_BASE_URL` is required when a key or model is set |
| `NOTES_DIR` | no | `/data/notes` | Writable capture folder (container path) |
| `BRIDGE_DB_PATH` | no | empty | Read-only gerbang-drive state (container path). Empty: no Drive, ingest checks are skipped |
| `STATE_DB_PATH` | no | `/state/bot.db` | Bot SQLite database |
| `LOG_LEVEL` | no | `INFO` | Log verbosity |
| `ASK_STREAMING_ENABLED` | no | `true` | Show `/ask` answers as a live draft (`sendMessageDraft`) while they are generated. Falls back to a normal reply |
| `FOLLOWUP_MAX_TURNS` | no | `5` | Follow-up chat turns kept (1-10) |
| `FOLLOWUP_IDLE_MINUTES` | no | `15` | Follow-up chat idle expiry in minutes (1-240). An existing value of 30 stays until edited |

## Pipeline monitor

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `DRIVE_MCP_HEALTH_URL` | no | empty | gerbang-drive health URL. Empty: no Drive health check |
| `HEALTHCHECK_ENABLED` | no | `true` | Monitor toggle |
| `HEALTHCHECK_CRON` | no | `0 9,14,19 * * 1-5` | Monitor schedule (UTC) |
| `INGEST_STUCK_MINUTES` | no | `60` | Stuck-ingest threshold |
| `ALERT_COOLDOWN_MINUTES` | no | `360` | Alert dedupe window |

## OpenRouter and AI

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `OPENROUTER_API_KEYS` | for AI | none | Comma-separated keys, rotated round-robin |
| `OPENROUTER_MODELS` | for AI | none | Ordered model fallback chain |
| `OPENROUTER_BASE_URL` | no | `https://openrouter.ai/api/v1` | API base |
| `OPENROUTER_TIMEOUT_SECONDS` | no | `30` | Per-request timeout |
| `OPENROUTER_COOLDOWN_RATE_LIMIT_SECONDS` | no | `60` | Key cooldown for 429/5xx/timeout |
| `OPENROUTER_COOLDOWN_AUTH_SECONDS` | no | `900` | Key cooldown for 401/402 |

## Hindsight

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `HINDSIGHT_API_BASE_URL` | yes | the Hindsight container hostname set in config/compose, port 8888 | Hindsight API. Example: `http://<hindsight-container-name>:8888` |
| `HINDSIGHT_API_TENANT_API_KEY` | yes | none | Hindsight bearer token |
| `HINDSIGHT_READ_BANKS` | no | `auto` | Unset/`auto`: discover all banks (including `personal`). Comma list: optional allowlist. `/ask` stays bankless either way |

## Daily capture

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `CAPTURE_AUDIO_MODELS` | no | `openai/whisper-large-v3-turbo,openai/whisper-large-v3` | Transcription models, comma list. Empty disables voice notes |
| `CAPTURE_VISION_MODELS` | no | empty | Vision models, comma list. Empty disables photo capture |
| `CAPTURE_AUDIO_MAX_SECONDS` | no | `600` | Max voice note length in seconds (1-3600) |
| `CAPTURE_AUDIO_MAX_BYTES` | no | `10485760` | Max voice note size in bytes (1-20971520) |
| `CAPTURE_IMAGE_MAX_BYTES` | no | `5242880` | Max photo size in bytes (1-20971520) |
| `CAPTURE_LINK_MAX_BYTES` | no | `2097152` | Max linked page download in bytes (1-8388608) |
| `CAPTURE_LINK_MAX_CHARS` | no | `8000` | Max characters of page excerpt kept in a note (500-100000) |
| `CAPTURE_CONCURRENCY` | no | `2` | Media or link captures processed at the same time (1-4) |

## Routines

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `STUDY_REFRESHER_ENABLED` | no | `true` | Read once to set the initial status of `Refresher pagi`, then ignored. Use `/routine` |
| `STUDY_REFRESHER_TIME` | no | `08:00` | Read once for the time of `Refresher pagi` (the configured time zone, Mon-Fri), then ignored. Use `/routine` |
| `MORNING_BRIEF_ENABLED` | no | `false` | Read once to set the initial status of `Brief pagi`, then ignored. Use `/routine` |
| `MORNING_BRIEF_TIME` | no | `07:45` | Read once for the time of `Brief pagi` (the configured time zone, Mon-Fri), then ignored. Use `/routine` |
| `GITHUB_TOKEN` | no | none | Optional read-only PR summary, data source of the `brief` routine kind |
| `GITHUB_REPOS` | no | none | `owner/repo,owner/repo`, data source of the `brief` routine kind |

## LMS

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `LMS_ENABLED` | no | `false` | Master switch for every LMS feature. `true` requires `LMS_BASE_URL` and `LMS_WS_TOKEN` |
| `LMS_WS_TOKEN` | with `LMS_ENABLED` | none | Moodle mobile web-service token. Secret, never logged |
| `LMS_GRADES_ENABLED` / `LMS_SUBMIT_ENABLED` | no | `false` / `false` | Opt-in for the grades tool and for assignment submission. Both need `LMS_ENABLED=true` |
| `LMS_BASE_URL` | no | `https://lms.example.com` | Moodle base URL (https, no credentials) |
| `LMS_SYNC_INTERVAL_MINUTES` | no | `60` | Sync interval (5-1440) |
| `LMS_KEEPALIVE_ENABLED` | no | `true` | Run the token keepalive job (only when `LMS_WS_TOKEN` is set) |
| `LMS_KEEPALIVE_INTERVAL_HOURS` | no | `6` | Keepalive interval in hours (1-168) |
| `LMS_REMINDER_STAGES_HOURS` | no | `72,24` | Reminder stages in hours before the deadline. `off` disables |
| `LMS_QUIET_START` / `LMS_QUIET_END` | no | `22:00` / `06:00` | Quiet hours (UTC). Notices are deferred |
| `LMS_SCHEDULE_FILE` | no | none | Optional JSON schedule file (container path) |
| `LMS_DB_PATH` | no | `/state/lms.db` | LMS SQLite database |
| `LMS_REQUEST_TIMEOUT_SECONDS` | no | `20` | Per-request timeout (1-120) |
| `LMS_MATERI_DOWNLOAD_ENABLED` | no | `false` | Opt-in download of new course files |
| `LMS_MATERI_DIR` | no | `/data/courses-materi` | Container path of the materials mount |
| `LMS_MATERI_MAX_MB` / `LMS_MATERI_MAX_PER_RUN` | no | `20` / `5` | Size cap per file (1-100) and files per sync (1-50) |
| `LMS_DOCS_DIR` | no | `/data/courses-lms` | Container path of the `_lms` docs mount. `off` disables the docs |
| `LMS_ONDEMAND_MAX_MB` | no | `45` | Max size of one on-demand LMS material download, in MB (1-100) |
| `LMS_TUGAS_DETAIL_MAX_ATTACH` / `LMS_TUGAS_DETAIL_TEXT_MAX_CHARS` / `LMS_TUGAS_DETAIL_MAX_MB` | no | 3 / 6000 / 8 | `lms_tugas_detail` limits: attachments per call (1-5), characters of text given to the model (500-20000), MB per attachment in memory (1-20, capped by `LMS_ONDEMAND_MAX_MB`) |

## Agent providers

The personal agent is on when at least one of NIM, Gemini or Groq has a key and a model.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `NVIDIA_API_KEY` | no | none | NVIDIA NIM key, provider 1 of the personal agent. **Secret**, never logged. Empty skips NIM |
| `NVIDIA_BASE_URL` | no | `https://integrate.api.nvidia.com/v1` | NIM base URL |
| `NVIDIA_MODEL` | no | empty | NIM model (no default; a key without a model disables the preset). It reads images |
| `GEMINI_API_KEY` | no | none | Gemini key, provider 2 (fallback). **Secret**, never logged |
| `GEMINI_MODEL` | no | empty | Gemini model. No default: a key without a model disables Gemini. Reads images |
| `GEMINI_BASE_URL` | no | `https://generativelanguage.googleapis.com/v1beta/openai` | Gemini OpenAI-compatible base URL |
| `GROQ_API_KEY` | no | none | Groq key, provider 3 (fallback). **Secret**, never logged |
| `GROQ_MODEL` | no | empty | Groq model. No default: a key without a model disables Groq |
| `GROQ_BASE_URL` | no | `https://api.groq.com/openai/v1` | Groq base URL |
| `GROQ_VISION` | no | `false` | Set `true` only if `GROQ_MODEL` accepts images. Otherwise Groq is skipped for photos |
| `AGENT_PROVIDER_ORDER` | no | `nim,openrouter,deepseek,gemini,groq` | Comma-separated provider order. Unknown or repeated names stop startup |
| `AGENT_NIM_TIMEOUT_SECONDS` | no | `120` | Read timeout for one NIM call (10-600) |
| `AGENT_FALLBACK_TIMEOUT_SECONDS` | no | `45` | Read timeout for one call to any other provider (5-300) |
| `AGENT_OPENROUTER_MODEL` | no | empty | OpenRouter model for the agent. No default: empty skips OpenRouter. Uses the first `OPENROUTER_API_KEYS` entry |
| `DEEPSEEK_API_KEY` | no | none | DeepSeek key. **Secret**, never logged |
| `DEEPSEEK_MODEL` | no | empty | DeepSeek model. No default: a key without a model skips DeepSeek |
| `DEEPSEEK_BASE_URL` | no | `https://api.deepseek.com` | DeepSeek base URL |

## Agent limits and tools

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `AGENT_MAX_STEPS` | no | `6` | Model calls per request (1-12) |
| `AGENT_MAX_TOOL_CALLS` | no | `8` | Tool calls per request (1-20) |
| `AGENT_TIMEOUT_SECONDS` | no | `90` | Time per request (10-300) |
| `AGENT_TOOL_TIMEOUT_SECONDS` | no | `20` | Time per tool call (2-120) |
| `AGENT_TOOL_OUTPUT_CHARS` | no | `6000` | Max characters of one tool result (500-20000) |
| `AGENT_RPM_LIMIT` | no | `20` | Local NIM requests per minute (1-40). The free 40 is shared with Hindsight |
| `AGENT_AUTH_COOLDOWN_SECONDS` | no | `900` | Seconds a provider is skipped after 401/403 (0 or more) |
| `AGENT_THINKING` | no | `false` | Sends `chat_template_kwargs.enable_thinking` to NIM |
| `AGENT_TOOL_FILTER` | no | `true` | Offer the model only the tools of the requested domain. Unclear or mixed requests still get every tool. Set `false` to compare with the old behavior |
| `AGENT_ROUTINE_MAX_STEPS` | no | `6` | Model calls per agent routine run (1-12) |
| `AGENT_ROUTINE_TIMEOUT_SECONDS` | no | `120` | Time per agent routine run (10-600) |
| `AGENT_ROUTINE_MAX_DOWNLOADS` | no | `3` | Max files an agent routine may download per run (0-20) |
| `MCP_SERVER_URL` | no | empty | MCP endpoint of gerbang-drive, for example `http://drive-mcp:8000/mcp`. Empty disables MCP tools |
| `MCP_AUTH_TOKEN` | no | none | Bearer token for the MCP server. **Secret**, never logged |
| `MCP_TOOLS_TTL_SECONDS` | no | `300` | Seconds before MCP tools are re-read in the background (1-86400) |
| `MCP_MAX_RESPONSE_BYTES` | no | `262144` | Max size of one MCP reply (1024-8388608) |

## Memory and primer

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `AGENT_CONTEXT_TURNS` | no | `8` | Question/answer pairs sent as chat context (0-20, 0 sends none) |
| `AGENT_CONTEXT_IDLE_HOURS` | no | `12` | Messages older than this are not sent as context (1-168) |
| `SESSION_SUMMARY_TTL_HOURS` | no | `72` | How long the compacted session summary stays available (1-720) |
| `PRIMER_TTL_SECONDS` | no | 900 | Cache time of the memory primer: bank list and a short `<profil-pengguna>` summary read (read only) from the `personal` bank. After expiry the old value is served while a background refresh runs; if Hindsight is down the turn continues without it (30-86400) |

## Media Perception Worker

All optional. Reuses `GROQ_API_KEY` and `OPENROUTER_API_KEYS`. See [Media Perception Worker](../explanation/media-perception-worker.md).

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `MEDIA_WORKER_ENABLED` | no | `true` | Master switch. `false` restores the old behavior |
| `MEDIA_VISION_CHAIN` | no | `groq,openrouter` | Provider order for photos (add `mistral` to use it) |
| `MEDIA_DOC_CHAIN` | no | `groq,openrouter` | Provider order for scanned PDF pages |
| `MEDIA_AUDIO_CHAIN` | no | `openrouter,groq` | Provider order for voice (add `mistral` to use it) |
| `MEDIA_GROQ_VISION_MODEL` | no | `qwen/qwen3.8-27b` | Groq vision model |
| `MEDIA_GROQ_AUDIO_MODEL` | no | `whisper-large-v3-turbo` | Groq speech-to-text model |
| `MEDIA_OPENROUTER_VISION_MODEL` | no | `nvidia/nemotron-3.5-super-vl:free` | OpenRouter vision model |
| `MEDIA_IMAGE_MAX_BYTES` | no | `1572864` | Largest image sent to the worker |
| `MEDIA_PDF_MAX_MB` | no | `6` | Largest PDF the scan path reads |
| `MEDIA_SCAN_MIN_CHARS` | no | `40` | Local text shorter than this makes a PDF a scan candidate |
| `MEDIA_SCAN_MAX_PAGES` | no | `2` | Pages read per scanned PDF |
| `MEDIA_PAID_OCR` | no | `false` | Allow Mistral OCR (paid) as the last PDF step |
| `MEDIA_RESULT_MAX_CHARS` | no | `1500` | Max characters of one worker result. A voice transcript may use up to `min(3000, 2 * value)` characters |
| `MEDIA_TIMEOUT_SECONDS` | no | `45` | Time per provider call |
| `MEDIA_VOICE_TO_AGENT` | no | `false` | Send voice transcripts to the Main Agent instead of capture |
| `MEDIA_LEGACY_IMAGE_TO_AGENT` | no | `false` | Emergency flag: send photos to the Main Agent directly (old path) |
| `MISTRAL_API_KEY` | no | empty | Optional Mistral key. **Secret**, never logged. Empty disables Mistral |
| `MISTRAL_OCR_MODEL` | no | `mistral-ocr-latest` | Mistral OCR model |
| `MISTRAL_AUDIO_MODEL` | no | `voxtral-mini-latest` | Mistral transcription model |
| `MISTRAL_VISION_MODEL` | no | `mistral-small-latest` | Mistral vision model |
| `MISTRAL_BASE_URL` | no | `https://api.mistral.ai/v1` | Mistral base URL |

## Uploads, Drive and preview

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `DRIVE_ROOT_DIR` | no | empty | Container path of the read-only Drive mount (compose mounts it at `/data/drive:ro`). Must be absolute. Empty disables the `drive_send` tool |
| `DRIVE_SEND_MAX_MB` | no | `45` | Max file size sent to Telegram, in MB (1-49) |
| `DRIVE_SCAN_MAX_ENTRIES` | no | `20000` | Max entries scanned when looking for close file names (1000-200000) |
| `DRIVE_MCP_BASE_URL` | no | origin of `MCP_SERVER_URL` | Base URL of gerbang-drive for `drive_upload` (needs `DRIVE_WRITE_ENABLED=true` there). Empty and no MCP URL disables upload |
| `DRIVE_MCP_TOKEN` | no | `MCP_AUTH_TOKEN` | Bearer token for `/upload`. **Secret**, never logged |
| `DRIVE_UPLOAD_MAX_MB` / `DRIVE_UPLOAD_TIMEOUT_SECONDS` | no | 20 / 120 | Upload size cap (1-20) and timeout (10-900) |
| `COURSE_FOLDERS_ENSURE_ENABLED` | no | true | Create `courses/<semester>/<matkul>/` folders after each LMS sync (needs the Gerbang Drive MCP server with write mode). When off or unreachable they appear at the first upload |
| `PREVIEW_BUTTON_ENABLED` | no | `true` | Show the Web App "Buka" preview button for Drive files and LMS materials. Needs gerbang-drive with `create_preview_link`; without it the bot falls back to `drive_send` |
| `ATTACHMENT_TTL_MINUTES` | no | 30 | How long each photo or file is remembered for "simpan ke Drive" (1-240) |
| `ATTACHMENT_MAX_ITEMS` | no | 10 | Attachments remembered per chat as a list; the oldest is dropped beyond this (1-30) |
| `SNIPPET_MAX_CHARS` / `SNIPPET_PDF_PAGES` / `SNIPPET_PDF_MAX_MB` | no | 1500 / 3 / 6 | Document snippet limits (200-6000, 1-5, 1-12) |

## Coolify and compose only

These are read by `docker-compose.yml` for the host side of a volume. The bot process does not read them. The host paths contain a Coolify service UUID, written here as `<service-uuid>`.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `DRIVE_MCP_STATE_HOST_PATH` | no | `/data/drive-mcp/state` | Compose only: host **directory** that contains gerbang-drive's `bridge.db` (see below) |
| `DRIVE_HOST_PATH` | no | `/data/coolify/services/<service-uuid>/data` | Compose only: host folder of the whole Drive, mounted read-only at `/data/drive` |
| `LMS_MATERI_HOST_PATH` | no | `/data/coolify/services/<service-uuid>/data/courses/_materi` | Compose only: host folder of the materials mount |
| `LMS_DOCS_HOST_PATH` | no | `/data/coolify/services/<service-uuid>/data/courses/_lms` | Compose only: host folder of the `_lms` mount |

## Notes

The personal agent is on when at least one of NIM, Gemini or Groq has a key and a model. With none, nothing changes. A bad value in an `AGENT_*`, `MCP_*` or `GROQ_VISION` variable makes the bot exit at startup with a log line naming the variable. The `.env` file reaches the container through `env_file`, so no compose change is needed for these variables.

If `OPENROUTER_API_KEYS` or `OPENROUTER_MODELS` is empty, text capture, `/status`, `/last`, `/undo` and the monitor still work. AI commands reply `AI belum dikonfigurasi.` Voice and photo capture reuse `OPENROUTER_API_KEYS`, `OPENROUTER_BASE_URL` and key cooldowns, and each is disabled on its own when its model list is empty. An invalid `CAPTURE_*` value makes the bot exit at startup with a log line naming the variable (never the value).

## Differences between the previous README table and the code

The previous README table was compared with `app/config.py`, `app/lms/config.py`, `app/media/config.py`, `.env.example` and `docker-compose.yml`. The code wins. This page already reflects the corrections.

- **Missing from the previous README table, present in code and `.env.example`:** `AGENT_TOOL_FILTER`, `AGENT_ROUTINE_MAX_DOWNLOADS`, `DRIVE_ROOT_DIR`, `DRIVE_SEND_MAX_MB`, `DRIVE_SCAN_MAX_ENTRIES`, and `LMS_ONDEMAND_MAX_MB` (only mentioned inside another row).
- **Missing from the previous README, present in `docker-compose.yml`:** `DRIVE_HOST_PATH` (host folder of the whole Drive, mounted read-only at `/data/drive`).
- **`AGENT_TOOL_FILTER` default.** The previous Media Perception Worker text said the Main Agent keeps `AGENT_TOOL_FILTER` at its default `false`. The code and `.env.example` default is `true`.
- **`TZ`.** The previous row said all schedules use UTC through `TZ`. Compose sets `TZ: UTC` under `environment:`, which overrides `.env`, and the code uses a fixed `UTC` zone.
- **`HINDSIGHT_API_BASE_URL` default.** The code default is a hostname with a random suffix. It is written here as the Hindsight container hostname set in config/compose, to avoid publishing the suffix.
- **`DRIVE_MCP_STATE_HOST_PATH`.** `.env.example` sets `/data/drive-mcp/state/bridge.db` (a file path). Compose appends `/bridge.db` itself, so the value must be the directory, as the previous README and the compose default (`/data/drive-mcp/state`) say.
- **`LMS_REQUEST_TIMEOUT_SECONDS`.** It exists in the code and in the previous README table, but not in `.env.example`.
- **Ranges of `MEDIA_*` variables** are not in the previous README. From the code: `MEDIA_IMAGE_MAX_BYTES` 10000-20971520, `MEDIA_PDF_MAX_MB` 1-20, `MEDIA_SCAN_MIN_CHARS` 0-2000, `MEDIA_SCAN_MAX_PAGES` 1-5, `MEDIA_RESULT_MAX_CHARS` 200-6000, `MEDIA_TIMEOUT_SECONDS` 5-180. Unknown provider names in a `MEDIA_*_CHAIN` stop startup.
- **Compose comments.** The comment above the `_materi` mount says to uncomment it, but the mount is already active. The comment on the Drive mount says to set `DRIVE_ROOT_DIR=/data/drive`, while `.env.example` leaves it empty, which disables `drive_send`.
