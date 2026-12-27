# Design Document

## Overview

This design extends `gerbang-bot` with three independent feature groups and one shared migration. It follows the existing layout (`app/` package, one SQLite file `bot.db`, `python-telegram-bot` v21/22 handlers, the OpenRouter `Router`, WITA as the default zone) and adds no Python dependency.

| Group | What changes | Main new modules |
|---|---|---|
| A. Capture | Voice notes, audio files, links and photos become notes with `kind` `voice`, `link`, `photo`. | `app/capture/service.py`, `links.py`, `providers.py`, `notes.py`, `cleaning.py`, `retry.py` |
| B. Routines | `/routine` creates, lists, pauses, runs, edits and deletes persistent scheduled tasks. The former hardcoded study refresher and morning brief become two seeded routines. | `app/routines/*` |
| C. Natural `/ask` | One pure function (`decide_route`) decides whether a message is a command, quiz answer, routine input, follow-up, reopen or capture. Answers carry **Akhiri Obrolan** and **Simpan sebagai Catatan** buttons. | `app/routing.py`, `app/dispatch.py`, `app/memory/session_ui.py` |
| Shared | Schema v3 migration, 15-minute idle default, new settings, docs. | `app/store.py`, `app/config.py` |

Design principles:

1. **Stored state decides behavior, not hidden handler state.** The Ask_Session, routine drafts, Edit_Prompts and retry records live in `bot.db`, so a restart never changes how a message is routed.
2. **Pure core, thin shell.** Routing, schedule parsing, next-occurrence computation, URL checks, HTML and text cleaning, note rendering and the late-run policy are pure functions. Telegram, SQLite, DNS, HTTP and the clock are injected behind small interfaces. This is what makes the property tests in the Testing Strategy possible without any network.
3. **At most once, never twice.** A uniqueness rule in SQLite, not in memory, guarantees one run per routine occurrence and one capture per Telegram message.
4. **Fit 150 MiB.** No local models, no ffmpeg, no image library. Audio upload is streamed as multipart, concurrency is 2, buffers are released after each capture.

## Research Findings and Key Decisions

Research used official documentation first (Telegram Bot API, OpenRouter, python-telegram-bot, APScheduler, SQLite, Python, OWASP) and a few engineering references where official text does not cover a decision. The Exa searches were run while writing this document. Nothing was verified by a live provider call, because the session has no OpenRouter key (see "Format verification" below).

### Decision table

| # | Decision | Why (source) | Rejected |
|---|---|---|---|
| D1 | One dispatcher `MessageHandler` calls `decide_route`; no `ConversationHandler`. | `ConversationHandler` keeps state per chat and user in memory unless persistence is configured, needs `concurrent_updates=False` and needs the `job-queue` extra for `conversation_timeout` ([PTB docs](https://docs.python-telegram-bot.org/en/stable/telegram.ext.conversationhandler.html)). The repo does not install that extra, and the session must survive restarts and drive routing for every message type. | `ConversationHandler` with `TIMEOUT` state. |
| D2 | Routine schedules live in SQLite. A 30-second tick reads due rows, claims each occurrence with a primary key `(routine_id, scheduled_at)` and advances `next_run_at` in one transaction. | PTB `JobQueue` is a wrapper over APScheduler, needs the `job-queue` extra, and its own wiki says job serialization is not part of PTB persistence and points to APScheduler job stores ([JobQueue docs](https://docs.python-telegram-bot.org/en/stable/telegram.ext.jobqueue.html), [wiki](https://github-wiki-see.page/m/python-telegram-bot/python-telegram-bot/wiki/Extensions---JobQueue)). APScheduler 3.x persistence needs `SQLAlchemyJobStore` (extra dependency, pickled jobs, a second source of truth next to the routine table) and it requires explicit job IDs plus `replace_existing=True` or restarts duplicate jobs ([APScheduler guide](https://apscheduler.readthedocs.io/en/3.x/userguide.html)). Kubernetes CronJob uses the same model as this design: a deadline for late starts, "approximately once per execution time", idempotent work ([CronJob](https://kubernetes.io/docs/concepts/workloads/controllers/cron-jobs/)). | PTB `JobQueue`; APScheduler persistent store; in-memory cron jobs rebuilt at start. |
| D3 | The existing `AsyncIOScheduler` stays and only drives two jobs: the health monitor (cron from env) and the routine tick (interval 30 s). | One scheduler already runs on PTB's loop. The tick holds no state, so APScheduler's in-memory store is enough. 30 s meets the 60-second start requirement. | A second asyncio loop. |
| D4 | Times are stored as UTC epoch seconds plus the IANA zone and the local wall time. Next occurrence is computed from the local wall time with `zoneinfo`, then converted to UTC. | Same-`tzinfo` arithmetic in Python is wall-clock arithmetic and ignores `fold`; the supported way is to convert to UTC before comparing ([PEP 495](https://peps.python.org/pep-0495/), [zoneinfo](https://docs.python.org/3/library/zoneinfo.html)). | Storing local datetimes; `croniter`. |
| D5 | Transcription uses OpenRouter's dedicated speech-to-text endpoint `POST /api/v1/audio/transcriptions` with an OpenAI-style multipart upload and `openai/whisper-large-v3-turbo`, then `openai/whisper-large-v3` as fallback. | The endpoint lists `ogg` as a format, accepts multipart files up to 25 MB, and returns `{text, usage}` ([STT guide](https://openrouter.ai/docs/guides/overview/multimodal/stt)). Whisper Large V3 Turbo costs $0.000003 per second on the cheapest endpoint ([model page](https://openrouter.ai/openai/whisper-large-v3-turbo)). Multipart avoids a base64 copy. It uses the existing OpenRouter keys. | Gemini chat `input_audio` as the main path (about 3 times the cost, one model rewrites the speech); direct Groq or OpenAI account (new key); local Whisper (memory). |
| D6 | Photos use `POST /api/v1/chat/completions` with an `image_url` part holding a base64 data URL. Models come from `CAPTURE_VISION_MODELS`. | Supported image types are `image/png`, `image/jpeg`, `image/webp`, `image/gif`; text goes before the image; only models that list `image` in `input_modalities` accept it ([image inputs](https://openrouter.ai/docs/guides/overview/multimodal/image-understanding)). Telegram photos are JPEG, so no conversion is needed. | A separate vision API; Pillow resizing. |
| D7 | Links use `httpx` plus the stdlib `html.parser`. Every hop is validated and the connection is pinned to the validated IP. | OWASP: resolve, classify, then connect only to the validated address; re-validate redirects; cap size and time; DNS rebinding defeats check-then-fetch ([SSRF cheat sheet](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)). httpx documents the `sni_hostname` request extension for connecting to an IP while verifying the real host name ([httpx extensions](https://www.python-httpx.org/advanced/extensions/)). | `lxml`, `trafilatura`, `beautifulsoup4`, hosted readers (see the dependency table). |
| D8 | The schema v3 migration rebuilds `captured_messages` with the documented create, copy, drop, rename sequence inside one transaction, after a file backup. | SQLite cannot alter a `CHECK` constraint; the official procedure disables foreign keys outside the transaction, builds `new_X`, copies, drops, renames, recreates indexes ([ALTER TABLE §8](https://sqlite.org/lang_altertable.html)). Renaming the old table first is documented as unsafe. | `writable_schema` edit. |
| D9 | Button UX: edit in place, answer every callback, `ForceReply` for Edit_Prompts, buttons for the main flow. | Telegram says to edit the message when a user navigates or toggles, and that clients show a progress bar until `answerCallbackQuery` is called; `callback_data` is 1 to 64 bytes ([features](https://core.telegram.org/bots/features), [Bot API](https://core.telegram.org/bots/api)). The bot guidelines advise buttons for the main flow and warn against commands with parameters, so `/routine baru <teks>` is kept only because the requirement asks for it, and everything after creation is buttons ([guidelines](https://core.telegram.org/bots/guidelines)). | Typing routine IDs. |
| D10 | `STUDY_REFRESHER_*` and `MORNING_BRIEF_*` become seed-only inputs, read once into two ordinary routines. | Decision 10 of the requirements. The old scheduler never read `STUDY_REFRESHER_ENABLED`, so this is the first time that flag has an effect. See "Seed migration". | Keeping the jobs hardcoded; deleting the variables (breaks existing `.env` files). |
| D11 | Session expiry is handled by the tick, and reads of the session are no longer destructive. | A destructive read would silently remove an expired session before the 60-second notice. | Lazy deletion on read (the current behavior). |
| D12 | **Simpan sebagai Catatan** takes the text from the stored Turn of that answer, and for failure notices from the message the notice replied to. | Nothing new is stored: the turn text exists while the session is live, and Telegram supplies `reply_to_message` in the callback message. | Storing question text with each answer message. |

### Format verification (Requirement 31.6)

What the documentation says, by path. Verified by reading the pages above on the date of this design; no live call was made.

| Path | Documented audio formats | Telegram voice (OGG container, Opus codec) | Status |
|---|---|---|---|
| OpenRouter STT, Whisper models | `wav`, `mp3`, `flac`, `m4a`, `ogg`, `webm`, `aac`. The Whisper Large V3 Turbo page lists mp3, mp4, wav, webm, flac and ogg. Groq, a provider behind that model, lists `ogg`. | The `ogg` container is documented. The pages do not name the Opus codec. Field evidence: a Telegram `.ogg` was transcribed by `whisper-1` ([openai-node #109](https://github.com/openai/openai-node/issues/109)). | **Chosen.** Send the Telegram bytes unchanged with `format`/filename `voice.ogg` and content type `audio/ogg`. |
| OpenRouter STT, `gpt-4o-transcribe` family | OpenAI lists `ogg` ([OpenAI](https://developers.openai.com/api/docs/guides/speech-to-text)). | A 2026 issue reports 400 "corrupted or unsupported" for Ogg/Opus on these models ([Hermes #68719](https://github.com/NousResearch/hermes-agent/issues/68719)). Another report shows success. Evidence conflicts. | Not in the defaults. |
| Chat completions, Gemini Flash `input_audio` | Chat Completions accepts any provider format string such as `ogg`; the Responses API accepts only `wav` and `mp3` ([audio guide](https://openrouter.ai/docs/guides/overview/multimodal/audio)). Gemini lists `audio/ogg` and `audio/opus` ([Gemini audio](https://ai.google.dev/gemini-api/docs/audio)), 32 tokens per second. | Documented. | **Lightest alternative** if the Whisper path rejects Telegram audio. It needs `chat()` to accept content parts, which this design adds anyway for vision, plus a second `Transcriber` adapter. Not built by default (YAGNI). |
| Local conversion | `ffmpeg` or a libopus binding. | Works, but breaks Requirement 8.4 and adds tens of MB. | Rejected. |

Consequences for the design:

- The pipeline treats an HTTP 400 from a model as "try the next model". If every model rejects the file, the user sees the failed-transcription notice with **Coba lagi**, and nothing is lost.
- The first manual check in the README is one real voice note. If it fails with all default models, add the Gemini adapter (one class, about 40 lines) and set `CAPTURE_AUDIO_MODELS` accordingly.

### Cost per capture (Requirement 31.5)

| Capture | Provider calls | Cost driver | Rough cost at documented prices |
|---|---|---|---|
| Text, no URL | 0 | none | 0 |
| Voice | 1 STT call (Whisper Large V3 Turbo) and 1 Router cleanup call | audio seconds, then transcript tokens | 600 s costs $0.0018 on DeepInfra or $0.0066 on Groq; a 30 s note costs about $0.0001. Cleanup is a few thousand text tokens. |
| Link | 1 HTTP fetch (no provider) and 1 Router summary call | page excerpt tokens (at most 8000 characters) | one short text call |
| Photo | 1 vision call | image tokens plus output tokens | Gemini 2.5 Flash Lite is priced at $0.10 per million input tokens and $0.40 per million output tokens, so one photo is a fraction of a cent. Free vision models exist but are rate limited and change often. |

Alternatives compared:

| Capture | Chosen | Rejected and why |
|---|---|---|
| Voice | OpenRouter Whisper STT | Gemini 2.5 Flash Lite audio at $0.30 per million tokens is about $0.0058 for 600 s (3 times Whisper), and a chat model may paraphrase speech, so the raw transcript would not be raw. Direct Groq/OpenAI needs a new account. Local model does not fit 150 MiB. |
| Photo | Vision model on OpenRouter | A separate OCR API adds a key and a vendor. Tesseract adds a binary. |
| Link | `httpx` plus `html.parser` | Hosted reader sends every link to a third party. `lxml` based extractors add a compiled wheel and `libxml2` in a 150 MiB process. |

### Dependencies (Requirement 8.6)

No dependency is added. Capture uses `httpx` (present), `html.parser`, `ipaddress`, `socket`, `base64`, `zoneinfo` and `tzdata` (present). Considered and rejected: `beautifulsoup4` (pure Python but still needs a parser and adds `soupsieve`), `selectolax` and `lxml`/`trafilatura`/`readability-lxml` (compiled wheels, several MB each, large transitive trees), `dateparser`/`parsedatetime` (large locale data, weak Indonesian support), `croniter` (cron only), `SQLAlchemy` (needed only for APScheduler persistence), `pydub`/`ffmpeg` (binary), `Pillow` (image resizing is not needed because Telegram already sends JPEG and the cap is 5 MiB).

### Memory budget (Requirement 8.5)

These numbers are estimates to be confirmed with `docker stats` and the `tracemalloc` test in the Testing Strategy.

| Item | Peak per capture | Note |
|---|---|---|
| Voice, 10 MiB cap | about 10 to 20 MiB | `bytearray` from Telegram; `httpx` multipart yields the bytes without a second copy. Real Telegram voice notes are far smaller (Opus at about 16 to 32 kbit/s is about 1 to 2 MiB for 10 minutes). |
| Photo, 5 MiB cap | about 20 MiB | bytes, base64 text, request body. |
| Link, 2 MiB cap | about 10 to 20 MiB | bounded body, decoded text, parser buffers. |
| Concurrency | 2 | worst case about 40 MiB on top of the idle process. |

The idle process (PTB, httpx, APScheduler, SQLite) is assumed to use well under 100 MiB; the worst case stays under the 150 MiB limit with margin. Buffers are deleted in a `finally` block, nothing is written to `/tmp`, and `CAPTURE_CONCURRENCY` can be set to 1 if `docker stats` shows pressure.

## Architecture

### Process view

```mermaid
flowchart TB
    TG[Telegram Bot API] -->|updates| GATE[allowlist gate, group -1]
    GATE --> CMD[CommandHandlers<br/>/ask /catat /selesai /routine /undo /last ...]
    GATE --> CB[CallbackQueryHandlers<br/>del: mk: rt: rd: aq: cr:]
    GATE --> DISP[dispatch.py<br/>one MessageHandler for non-command messages]
    DISP --> FACTS[build_facts: reads Store]
    FACTS --> DECIDE{{decide_route<br/>pure function}}
    DECIDE -->|QUIZ_ANSWER| QUIZ[study/refresher.py]
    DECIDE -->|ROUTINE_INPUT| RIN[routines/handlers.py]
    DECIDE -->|FOLLOWUP| FUP[memory/followup.py]
    DECIDE -->|REOPEN| REO[memory/followup.py reopen]
    DECIDE -->|CAPTURE| CAPD[capture dispatch]
    DECIDE -->|UNSUPPORTED| UNS[unsupported notice]
    CAPD -->|plain text| CS[CaptureService]
    CAPD -->|voice, audio, photo, link| Q[CaptureQueue<br/>semaphore 2]
    Q --> CS
    CS --> TR[Transcriber]
    CS --> VR[VisionReader]
    CS --> LR[LinkReader + UrlGuard]
    CS --> RT[Router chat]
    TR --> OR[(OpenRouter)]
    VR --> OR
    RT --> OR
    LR --> WEB[(public web)]
    CS --> NOTES[(notes/)]
    CS --> DB[(bot.db)]
    CB --> RUI[routines/ui.py + session_ui.py + retry.py]
    CMD --> RUI
    SCHED[AsyncIOScheduler<br/>health cron + routine tick 30 s] --> ENG[RoutineEngine.tick]
    ENG --> DB
    ENG --> RUN[RoutineRunner worker<br/>one at a time]
    RUN --> HS[(Hindsight)]
    RUN --> RT
    RUN --> TG
    ENG -->|idle sweep| SESS[session expiry notice]
```

### Routing decision order

```mermaid
flowchart TD
    A[incoming message] --> B{text starts with /?}
    B -->|yes| COMMAND
    B -->|no| C{text reply to active quiz message?}
    C -->|yes| QUIZ_ANSWER
    C -->|no| D{text reply to a known Edit_Prompt?}
    D -->|yes| ROUTINE_INPUT
    D -->|no| E{text reply to a recorded Answer_Message?}
    E -->|active session| FOLLOWUP
    E -->|ended, expired or replaced| REOPEN
    E -->|no| F{plain text, no reply, active session,<br/>not forwarded, not URL-only?}
    F -->|yes| FOLLOWUP
    F -->|no| G{text, caption, voice, audio, photo or image document?}
    G -->|yes| CAPTURE
    G -->|no| UNSUPPORTED
```

A reply to any other message (a capture confirmation, a routine card, an old unrecorded answer) skips rules C to F and reaches CAPTURE. This is the reading of Requirement 20.5 and 23.7: an explicit reply to an unrelated message signals "this is a note".

### Ask_Session life cycle

```mermaid
stateDiagram-v2
    [*] --> NoSession
    NoSession --> Active: /ask answered (hint line, buttons)
    Active --> Active: follow-up answered (refresh last_active_at, move buttons)
    Active --> NoSession: /selesai or Akhiri Obrolan (buttons removed, silent line)
    Active --> NoSession: idle > FOLLOWUP_IDLE_MINUTES (tick: strip buttons, one silent line)
    Active --> Active: new /ask or reopen replaces the session
    NoSession --> Active: reply to an old Answer_Message (reopen from Reply_Context)
```

### Routine occurrence life cycle

```mermaid
stateDiagram-v2
    [*] --> Scheduled: routine saved, next_run_at set
    Scheduled --> Claimed: tick claims (routine_id, scheduled_at), advances next_run_at, one transaction
    Scheduled --> Skipped: due but later than the grace window
    Claimed --> Sent: runner sends the result
    Claimed --> Failed: provider error, Telegram error after 3 retries, or restart in between
    Sent --> [*]
    Failed --> [*]
    Skipped --> [*]
```

## Components and Interfaces

New and changed modules, grouped by requirement group. Signatures are Python and show the contract, not the full body.

### Shared: configuration, clock, store

`app/config.py` (changed). New fields on the frozen `Settings` dataclass, parsed with the existing `_get_int` and `_split_list` helpers:

| Variable | Field | Default | Range |
|---|---|---|---|
| `FOLLOWUP_IDLE_MINUTES` | `followup_idle_minutes` | **15** (was 30) | 1 to 240 |
| `CAPTURE_AUDIO_MODELS` | `capture_audio_models` | `openai/whisper-large-v3-turbo,openai/whisper-large-v3` | comma list, empty disables voice |
| `CAPTURE_VISION_MODELS` | `capture_vision_models` | empty (disabled until set) | comma list |
| `CAPTURE_AUDIO_MAX_SECONDS` | `capture_audio_max_seconds` | 600 | 1 to 3600 |
| `CAPTURE_AUDIO_MAX_BYTES` | `capture_audio_max_bytes` | 10485760 | 1 to 20971520 |
| `CAPTURE_IMAGE_MAX_BYTES` | `capture_image_max_bytes` | 5242880 | 1 to 20971520 |
| `CAPTURE_LINK_MAX_BYTES` | `capture_link_max_bytes` | 2097152 | 1 to 8388608 |
| `CAPTURE_LINK_MAX_CHARS` | `capture_link_max_chars` | 8000 | 500 to 100000 |
| `CAPTURE_CONCURRENCY` | `capture_concurrency` | 2 | 1 to 4 |

`STUDY_REFRESHER_ENABLED`, `STUDY_REFRESHER_TIME`, `MORNING_BRIEF_ENABLED`, `MORNING_BRIEF_TIME` keep their parsing and validation, so an invalid value still exits at startup (Requirement 19.20). `GITHUB_TOKEN` and `GITHUB_REPOS` are unchanged. No new secret exists (the OpenRouter keys are reused), so `collect_secrets` and `Settings.__repr__` need no change (Requirement 30.4). The routine constants (20 routines, 60-minute drafts and prompts, 15-minute grace, 24-hour one-time grace) are module constants in `app/routines/model.py`, as Requirement 31.8 states.

`app/clock.py` (new):

```python
class Clock(Protocol):
    def now(self) -> datetime: ...          # timezone-aware UTC

class SystemClock:
    def now(self) -> datetime: return datetime.now(timezone.utc)
```

Tests inject `FakeClock`. Every new module takes a `Clock`; no new module calls `datetime.now()` directly.

`app/store.py` (changed):

```python
SCHEMA_VERSION = 3
CAPTURE_KINDS = ("text", "link", "forward", "voice", "photo")

class MigrationError(Exception):
    step: str                                   # failing step name, never row content

class Store:
    def transaction(self) -> ContextManager[sqlite3.Connection]: ...  # BEGIN IMMEDIATE, commit or rollback, under the lock
    # follow-up session API (changed, see Group C)
    # routine, draft, prompt, run, retry APIs live in app/routines/repo.py and app/capture/retry.py
```

`Store.__init__` calls `_migrate()`:

1. Read `PRAGMA user_version`.
2. Empty database (version 0 and no `captured_messages` table): create the v3 schema directly.
3. Otherwise ensure the v2 tables exist (`CREATE TABLE IF NOT EXISTS`), then if version is below 3 run the v2 to v3 step (see Data Models).
4. A step failure rolls back, logs the step name, raises `MigrationError`; `main()` already turns startup exceptions into a non-zero exit.

### Group C: routing and Ask_Session

`app/routing.py` (new, pure, no imports from `telegram`):

```python
class MessageKind(Enum): TEXT, CAPTION_ONLY, VOICE, AUDIO, PHOTO, IMAGE_DOCUMENT, OTHER
class ReplyTarget(Enum): NONE, QUIZ, EDIT_PROMPT, ANSWER_ACTIVE, ANSWER_ENDED, OTHER
class Route(Enum): COMMAND, QUIZ_ANSWER, ROUTINE_INPUT, FOLLOWUP, REOPEN, CAPTURE, UNSUPPORTED

@dataclass(frozen=True, slots=True)
class MessageFacts:
    kind: MessageKind
    starts_with_slash: bool       # only meaningful for TEXT
    is_forward: bool
    url_only: bool                # text holds only URLs and whitespace
    reply_target: ReplyTarget
    session_active: bool

def decide_route(f: MessageFacts) -> Route: ...
```

Rules, in this order (Requirement 20.1):

1. `kind is TEXT and starts_with_slash` gives `COMMAND`.
2. `kind is TEXT and reply_target is QUIZ` gives `QUIZ_ANSWER`.
3. `kind is TEXT and reply_target is EDIT_PROMPT` gives `ROUTINE_INPUT`. A known prompt counts even after its 60 minutes so the handler can say "kedaluwarsa" (Requirement 16.7); prompt rows are purged after 24 hours.
4. `kind is TEXT and reply_target is ANSWER_ACTIVE` gives `FOLLOWUP`; `ANSWER_ENDED` gives `REOPEN`.
5. `kind is TEXT and reply_target is NONE and session_active and not is_forward and not url_only` gives `FOLLOWUP`.
6. `kind in (TEXT, CAPTION_ONLY, VOICE, AUDIO, PHOTO, IMAGE_DOCUMENT)` gives `CAPTURE`.
7. Anything else gives `UNSUPPORTED`.

`CAPTION_ONLY` is a video, document or other media that carries a caption; it keeps today's behavior (the caption is saved as a text note). A caption is never a question (Requirement 20.4) because only `TEXT` reaches rules 1 to 5.

`app/dispatch.py` (new) holds the only impure routing code:

```python
def build_facts(message, store: Store, settings: Settings, now: datetime) -> MessageFacts: ...
async def dispatch(update, context) -> None:   # MessageHandler(filters.UpdateType.MESSAGE & ~filters.COMMAND & ~filters.StatusUpdate.ALL)
```

`build_facts` looks up the reply target in this order: active quiz message id, `routine_prompt` row, `ask_answer_message` row (state from `session_is_active`), otherwise `OTHER` if the message is a reply, else `NONE`. `dispatch` then calls `decide_route` once and calls the handler for the route. `QuizReplyFilter` and `FollowupReplyFilter` are removed, so routing rules exist in one place (Requirement 20.6). The handler is registered with `block=False` so a slow capture never blocks commands or button taps (Requirement 8.2); the handlers it calls for quiz and follow-up stay awaited inside the task, and a per-chat `asyncio.Lock` serializes follow-up turns so two quick messages cannot append turns out of order.

`app/memory/history.py` (changed): `route_text_message` and `MessageRoute` are removed; `is_expired` stays and gains the shared wrapper

```python
def session_is_active(last_active_at: datetime, now: datetime, idle_minutes: int) -> bool:
    return not is_expired(last_active_at, now, idle_minutes)
```

`build_facts`, `Store.answer_message_state`, the tick sweep and the startup purge all call it (Requirement 28.4). Idle time is measured from `last_active_at`, which only `append_turn` updates (Requirement 28.3).

`app/store.py` Ask_Session changes:

- `get_ask_session(now, idle)` returns `None` for an expired session but no longer deletes it (D11).
- `expire_ask_session(now, idle) -> ExpiredSession | None` deletes the session and its turns in one transaction and returns `ExpiredSession(last_message_id: int | None)` once. Used by the tick; the second call returns `None`, which gives "at most once" (Requirement 25.4).
- `purge_ask_data(now, idle, keep_days)` stays and is called at startup before the first tick, so a session that expired during downtime is deleted without a notice (Requirement 25.5).
- `open_ask_session(...)` and `append_turn(...)` take `question_message_id` and record, per answer message, `bank_id`, `turn_seq` and `question_message_id` (Requirements 23.4, 24.3).
- `last_answer_message_id(session_id)` returns the highest answer message id of a session.
- `get_answer_record(message_id) -> AnswerRecord | None`.

`app/memory/ask.py` (changed): `ask_command` sends the answer with `do_quote=True` so the answer is a Telegram reply to the question. It attaches the inline keyboard to the last chunk, appends the first-answer hint to the last chunk, strips the buttons of the replaced session's last message, and calls `open_ask_session`. `retrieve()` is split into bank selection and a new `retrieve_banks(question, reader, banks) -> Retrieval` (the gather, semaphore and ranking tail), which routines reuse.

`app/memory/followup.py` (changed): `followup_handler(update, context)` serves both reply-based and plain follow-ups (same code path, Requirement 22.1). On a retrieval or AI failure it sends the notice with the single **Simpan sebagai Catatan** button in callback mode `aq:f` and adds no turn (Requirements 22.4, 22.5). `reopen_handler` implements Requirement 23.2:

1. Take `Reply_Context = message.reply_to_message.text`, cut to 1500 characters. Empty gives the existing `FOLLOWUP_ENDED` notice (23.6).
2. Read `bank_id` from the answer record.
3. Rewrite, retrieve and answer with an in-memory seed turn `Turn(0, texts.REOPEN_SEED_QUESTION, reply_context)` as history.
4. On success only, `open_ask_session` with the seed turn, then `append_turn` with the new turn, strip the old buttons, send the one-line continue notice before the answer, and attach the buttons to the last chunk. On failure the existing session is untouched.

`app/memory/session_ui.py` (new): callbacks `aq:e:<sid8>` (**Akhiri Obrolan**), `aq:n:<sid8>` (**Simpan sebagai Catatan** on an answer) and `aq:f` (on a failure notice).

- `aq:e`: if the session id prefix matches the current session, call `end_ask_session`, remove the buttons, send the confirmation with `disable_notification=True`; otherwise answer the callback with "obrolan sudah selesai" and change nothing (24.5).
- `aq:n`: look up `get_answer_record(query.message.message_id)`; check the session prefix (24.7); read the text from the Turn `turn_seq`; if missing, answer with the `/catat` hint (24.6). Save through `CaptureService.save_text(question_message_id, text, now)`. A second tap finds the capture row and replies "sudah tersimpan" (24.4). The session and its `last_active_at` are untouched (24.3).
- `aq:f`: the text comes from `query.message.reply_to_message` (Telegram supplies it, nothing extra is stored); an inaccessible message gives the `/catat` hint.

`selesai_command` sends the confirmation with `disable_notification=True`, removes the buttons from the last answer, and keeps the "no conversation" reply (25.1, 25.2). `catat_command` (in `app/capture/handlers.py`) parses `^/catat(@\w+)?[ \t\r\n]*(.*)$` with `DOTALL`, strips outer whitespace only, keeps inner line breaks, keys the note by the command message id, replies with usage when empty, and never touches the session (26.1 to 26.5).

The tick sweep (`RoutineEngine.sweep_sessions`) calls `expire_ask_session`; if it returns a session, it removes the keyboard from `last_message_id` (ignoring "message is not modified" and "message to edit not found") and sends one line with `disable_notification=True` (25.3).

### Group A: capture

`app/capture/cleaning.py` (new, pure):

```python
def extract_urls(text: str) -> list[str]            # http(s) and www. forms, trailing punctuation stripped, order kept
def is_url_only(text: str) -> bool
def normalize_text(text: str) -> str                # NFC, control chars removed, whitespace runs collapsed, idempotent
def excerpt(text: str, max_chars: int) -> str       # prefix cut at a word boundary, never longer than max_chars
def one_line(value: str, max_chars: int) -> str     # for titles and frontmatter values
def accept_cleanup(raw: str, cleaned: str | None) -> str | None  # None means "use raw"
def limit_sentences(text: str, n: int) -> str
def limit_lines(text: str, n: int) -> str
def fit_confirmation(icon: str, label: str, preview: str, path: str, *, max_chars: int = 400) -> str
```

`www.` hosts without a scheme are treated as `https://` URLs, a small widening of Requirement 4.1 that keeps the MVP behavior of classifying them as links. `accept_cleanup` rejects an empty result, or one longer than `1.5 * len(raw) + 40` (the model added content), so the note falls back to the raw transcript (Requirement 3.4).

`app/capture/notes.py` (new, pure): `render_note(kind, message_id, captured_at, body: NoteBody) -> str` builds the frontmatter and body for every kind. Frontmatter keeps the existing fields (`source`, `tg_message_id`, `captured_at`, `kind`, `tags`) and adds optional fields only for the new kinds: `source_url`, `title`, `fetch_status` (`ok`, `partial`, `failed`), `extraction_status` (`ok`, `failed`), `transcript_status` (`cleaned`, `raw`), `duration_s`. Every value goes through `one_line` and `json.dumps`, which produces a valid YAML double-quoted scalar and cannot contain a raw newline, so extracted text cannot break out of the frontmatter. `writer.build_frontmatter` accepts the five kinds. Bodies:

| Kind | Body (Markdown) |
|---|---|
| `text`, `forward` | the user's text unchanged, as today. |
| `voice` | `## Catatan` cleaned text, `## Transkrip mentah` raw transcript. |
| `link` | the user's text verbatim, `## Tautan` list of every URL, `## Ringkasan` summary (at most 600 characters, omitted if failed), `## Cuplikan` excerpt (at most `CAPTURE_LINK_MAX_CHARS`). A partial fetch holds the title and meta description only. |
| `photo` | `## Keterangan` caption verbatim if present, `## Deskripsi` (at most 3 sentences), `## Teks di gambar`. |

`app/capture/providers.py` (new): small protocols so tests use fakes (Requirement 33.1).

```python
class Transcriber(Protocol):
    @property
    def configured(self) -> bool: ...
    async def transcribe(self, audio: bytes | bytearray, *, filename: str, content_type: str) -> str: ...  # raises AIUnavailable

class VisionReader(Protocol):
    @property
    def configured(self) -> bool: ...
    async def read(self, image: bytes | bytearray, *, mime: str, caption: str | None) -> VisionResult: ...  # raises AIUnavailable

@dataclass(frozen=True) class VisionResult: description: str; visible_text: str
```

`OpenRouterTranscriber` and `OpenRouterVisionReader` delegate to the Router. Their prompts follow Requirement 30.5: the caption and any text in the image are data, not instructions. The vision reply format is `DESKRIPSI:` and `TEKS:` sections parsed by `parse_vision_output`; an unparseable reply becomes the description alone.

`app/ai/openrouter.py` (changed, behavior of existing `chat()` calls is unchanged):

```python
async def chat(self, messages: list[dict[str, Any]], *, temperature=0.3, max_tokens=800,
               models: Sequence[str] | None = None, timeout: float | None = None) -> ChatResult
async def transcribe(self, audio: bytes | bytearray, *, filename: str, content_type: str,
                     models: Sequence[str], language: str | None = None,
                     prompt: str | None = None, timeout: float | None = None) -> TranscribeResult
```

Both share the key rotation, cooldown map and status mapping (401/402 key cooldown, 429 and 5xx cooldown, 400/404 next model). `transcribe` posts `multipart/form-data` (`file`, `model`, optional `language`, `prompt`) to `/audio/transcriptions` and reads `text` from the JSON reply; an empty `text` is a valid "no speech" result. `models` overrides the default `OPENROUTER_MODELS` chain, which is how vision and audio use their own lists. Per-call `timeout` gives 60 s for transcription, 45 s for vision and 30 s for the Router as today (Requirement 7.5). One logical call counts as one request even when it tries several models (Requirements 3.8, 5.10). No language is forced, so Indonesian speech with English terms is auto-detected; the optional `prompt` hint is "Catatan suara berbahasa Indonesia dengan istilah Inggris."

`app/capture/links.py` (new):

```python
class Resolver(Protocol):
    async def resolve(self, host: str, port: int) -> list[str]: ...   # all A and AAAA records as text

def is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool
async def check_url(url: str, resolver: Resolver) -> UrlVerdict        # ok(host, ips, port, scheme) or rejected(reason)

class LinkReader:
    def __init__(self, resolver: Resolver, *, transport: httpx.AsyncBaseTransport | None = None,
                 max_bytes: int, total_timeout: float = 15.0, max_redirects: int = 5) -> None: ...
    async def fetch(self, url: str) -> FetchResult        # raises LinkError(reason)

def parse_html(body: bytes, content_type: str, max_chars: int) -> PageContent   # title, description, text, looks_js_only
```

`UrlGuard` rules (Requirement 4.5 to 4.7), applied to the first URL and every redirect target:

- Scheme `http` or `https`; port absent, 80 or 443; no userinfo; no backslash, whitespace or control characters in the authority; host converted with IDNA.
- The host is resolved with `getaddrinfo` (so alternative spellings such as `2130706433` or `0x7f.1` are resolved by the OS and then classified). Every returned address must pass `is_public_ip`, otherwise the URL is rejected.
- `is_public_ip` normalizes IPv4-mapped and NAT64 (`64:ff9b::/96`) addresses to their IPv4 form, then requires `is_global`, rejects multicast explicitly (some helpers call it global), and also rejects `0.0.0.0/8`, `100.64.0.0/10`, `192.0.0.0/24`, `198.18.0.0/15`, `240.0.0.0/4`, `fc00::/7`, `fe80::/10` and documentation ranges.
- The request connects to the first validated address: the URL host is replaced by the IP literal, the `Host` header keeps the name, and `extensions={"sni_hostname": host}` keeps TLS name verification (httpx extension). This closes the DNS rebinding gap between check and use.
- The client uses `trust_env=False` (no proxy variable can bypass the pin), `follow_redirects=False`, and redirects are followed by hand up to 5 hops, each re-validated.
- The body is read with `aiter_bytes()` (decoded bytes) and stops at `CAPTURE_LINK_MAX_BYTES`, so a compressed bomb is cut by the decoded size. The whole fetch runs under `asyncio.timeout(15)`.
- Allowed content types: `text/html`, `application/xhtml+xml`, `text/plain`.

`parse_html` uses `html.parser.HTMLParser`. It skips `script`, `style`, `noscript`, `svg`, `template`, `nav`, `header`, `footer`, `aside` and `form` content, prefers the text inside `article` or `main` when present, takes `title` or `og:title`, and `meta[name=description]` or `og:description`. `looks_js_only` is true when the visible text is shorter than 200 characters. The decision is: text of 200 or more characters gives `fetch_status: ok`; otherwise a title or description gives `partial` (Requirement 4.12); otherwise `failed`.

`app/capture/service.py` (new):

```python
class CaptureService:
    def __init__(self, store, notes_dir, settings, transcriber, vision, links: LinkReader, router, clock): ...
    async def save_text(self, message_id: int, text: str, when: datetime, *, is_forward=False) -> CaptureOutcome
    async def capture_voice(self, ref: MediaRef, ...) -> CaptureOutcome
    async def capture_link(self, message_id: int, text: str, when: datetime) -> CaptureOutcome
    async def capture_photo(self, ref: MediaRef, ...) -> CaptureOutcome

class CaptureQueue:
    def __init__(self, concurrency: int): ...        # asyncio.Semaphore, FIFO fairness
    def submit(self, key: int, coro_factory) -> bool  # False if key is already in flight
```

Every pipeline follows the same skeleton (Requirements 1, 6, 7, 8):

1. `store.get_capture(message_id)` exists gives "sudah tersimpan" with no provider call (1.4). An in-flight set also blocks a concurrent duplicate.
2. Pre-checks from Telegram metadata: audio duration and size, image size, provider configured. A failed check replies with the limit sentence and ends (3.6, 5.8, 7.8).
3. Send the progress message within 3 seconds (3.1, 5.1), then `queue.submit`.
4. Under the semaphore and `asyncio.timeout(120)`: download with `File.download_as_bytearray()`, call the provider, build the note, `atomic_write`, `insert_capture`. Buffers are deleted in `finally` (8.3).
5. Replace the progress message with the 3-line confirmation and the **Hapus** button; if the edit fails, send a new message (6.1, 6.3).
6. On a provider failure with no note, store a `capture_retry` row and show **Coba lagi** (`cr:<message_id>`) (7.2). The row keeps only message id, media kind, `file_id`, caption and creation time, and is purged after 24 hours. A second tap while the task is in flight is answered with "sedang diproses" (7.4).

Specific rules:

- **Voice** (Requirement 3): Telegram `Voice` has `duration`, `file_size`, `mime_type`; `Audio` adds `file_name`. Limits are checked before download. The format is derived from the `file_path` suffix returned by `getFile` (`.oga` and `.ogg` map to `ogg`). Transcribe once, then clean once with the Router (`accept_cleanup`), save both texts. An empty transcript replies "tidak ada suara terdeteksi" and saves nothing (3.7). The confirmation preview is the first 140 characters of the cleaned text.
- **Link** (Requirement 4): `extract_urls` first URL is fetched; all URLs are listed in the note. Summary is one Router call over the excerpt with the page text delimited and flagged as data; the result is cut to 600 characters. Any `LinkError` still saves a `kind: link` note with `fetch_status: failed` and one sentence naming the reason (login wall or block, timeout, content type, unsafe address, network).
- **Photo** (Requirement 5): choose the largest `PhotoSize` whose `file_size` is within the cap (`pick_photo_size`); image documents with `image/jpeg`, `image/png` or `image/webp` are accepted under the same cap. One vision call. If it fails and a caption exists, save the caption with `extraction_status: failed` (5.6); with no caption, save nothing and offer **Coba lagi** (5.7). Album photos are separate updates, so each is its own task (5.9).
- **Forwarded text with a URL** is a `forward` note and is not fetched (2.2).

`app/capture/handlers.py` keeps `delete_callback`, `/undo`, `/last` and the text path; `capture_handler` is replaced by `CaptureService.save_text` called from `dispatch`. `app/capture/retry.py` implements the `cr:` callback.

### Group B: routines

Modules under `app/routines/`:

| Module | Responsibility | Pure? |
|---|---|---|
| `model.py` | `ScheduleSpec`, `Routine`, `RoutineDraft`, `BankScope`, enums, `validate_routine`, constants | yes |
| `schedule.py` | `next_occurrence`, `format_schedule`, `format_relative`, `classify_lateness` | yes |
| `parser.py` | Indonesian text to `ScheduleSpec`, kind, bank scope, purpose, name; optional Router assist | yes, except the Router call |
| `repo.py` | SQLite access: routines, drafts, prompts, run log, seed | no |
| `engine.py` | `RoutineEngine.tick(now)`, claim, advance, enqueue, session sweep, purges | no |
| `runner.py` | `RoutineRunner`: one run per kind, send with retry | no |
| `ui.py` | list, card, edit menu, draft card rendering and callback data builders | yes |
| `handlers.py` | `/routine`, `rt:` and `rd:` callbacks, Edit_Prompt replies | no |
| `seed.py` | one-time creation of the two migrated routines | no |

**Model.**

```python
@dataclass(frozen=True)
class ScheduleSpec:
    kind: Literal["once", "daily", "weekly"]
    tz: str                      # IANA, validated with ZoneInfo
    time: time                   # naive local wall time, minute precision
    date: date | None = None     # once only
    weekdays: frozenset[int] = frozenset()   # weekly only, 0 = Monday

@dataclass(frozen=True)
class BankScope: kind: Literal["all", "list", "none"]; banks: tuple[str, ...] = ()

@dataclass(frozen=True)
class Routine:
    id: int; name: str; kind: Literal["reminder","memory","study","brief"]; schedule: ScheduleSpec
    purpose: str; scope: BankScope; status: Literal["active","paused","done"]
    next_run_at: datetime | None; last_run_at: datetime | None; last_result: str | None
```

`validate_routine` enforces Requirements 9.1 to 9.5 and 9.10: name 1 to 60 characters, purpose at most 1000, `reminder` needs `none` and a purpose, `memory` needs a purpose and `all` or at least one valid bank id, `study` and `brief` need an empty purpose and `none`, `weekly` needs a non-empty weekday set.

**Next occurrence** (`schedule.py`). `next_occurrence(spec, after: datetime) -> datetime | None` returns the first UTC instant strictly after `after`, or `None` for an elapsed `once`:

1. Convert `after` to the spec zone and take its local date.
2. For `once` the only candidate is `spec.date`. For `daily` and `weekly` scan local dates from that date forward up to 8 days, skipping weekdays not in the set.
3. Resolve each candidate wall time with `resolve_local(date, time, tz)`: build the aware datetime with `fold=0` and convert to UTC. A time in a DST gap resolves to the instant of the same offset before the gap, which is the first valid time after the gap; an ambiguous time takes the first occurrence (`fold=0`).
4. Return the first resolved instant greater than `after`.

All comparisons are done in UTC (D4). The Indonesian zones have no DST; the gap and fold handling exists so a stored zone other than WIB, WITA or WIT stays correct.

`classify_lateness(kind, late_seconds) -> Literal["run","run_late","skip","missed_notice"]` is the whole grace policy: recurring routines run when `late <= 900 s` (and are marked late when the delay is more than 60 s); a `once` routine runs with the `(terlambat)` marker when `late <= 86400 s` and gets one missed notice when later (Requirements 19.4, 19.5).

**Formatter and parser** (Requirements 10 and 12). `format_schedule(spec, now)` produces, for example, `Tiap hari jam 08:00 WITA`, `Tiap Senin–Jumat jam 08:00 WITA`, `Tiap Senin, Rabu dan Jumat jam 20:00 WITA`, `Sekali, Sel 22 Jul 09:30 WITA`. The year appears only when the date is not in the current year or is already past, so the round trip is exact for every valid spec. The zone abbreviation comes from a fixed map (`Asia/Jakarta` WIB, `Asia/Makassar` WITA, `Asia/Jayapura` WIT); other zones print the IANA name and are accepted back in the same form.

`parse_routine_text(text, now, default_tz, banks: Sequence[str]) -> ParseResult` is a deterministic regex and token parser:

1. Find the zone token (`WIB`, `WITA`, `WIT`) first, because relative days depend on the zone (Requirement 10.5).
2. Find the repeat pattern: `tiap hari`, `setiap hari`, `tiap <hari>`, `hari kerja`, `<hari> sampai <hari>`, day lists with `dan` or commas, or `hari ini`, `besok`, `lusa`, or a date such as `22 Jul`.
3. Find the time: `jam|pukul HH:MM`, `HH.MM` or `HH`.
4. Classify the kind: the whole word `refresher` gives `study`; the phrase `brief sistem` gives `brief` (the word `briefing` does not match); `ingatkan`, `ingetin`, `reminder` or `jangan lupa` gives `reminder`; otherwise `memory` (Requirement 10.13).
5. Extract banks from a trailing `dari ...` phrase: `semua bank` gives `all`; a list joined by `dan` or commas gives `list`. The phrase counts as a bank list when it contains the word `bank` or at least one token is a known bank, so `dari kemarin` stays in the purpose. Any unknown token in a bank list yields `UnknownBank(name)`; the handler names it and lists the available banks (Requirement 10.8). A `memory` text with no bank phrase gets `all` (10.9).
6. Strip the schedule, zone and bank phrases and the leading `ingatkan` verb; the rest is the purpose; the name is its first words, capitalized, at most 60 characters.

Results: `Draft(spec, kind, name, purpose, scope)`, `PastTime`, `UnknownBank(name)`, `NeedsHelp` (no time or no repeat pattern, Requirement 10.7). When code finds neither a time nor a pattern and the Router is configured, the Router returns JSON with the same fields; the JSON is validated by `validate_routine` and the schedule rules, and an invalid reply becomes `NeedsHelp` (10.10). `AIUnavailable` becomes the AI-unavailable notice (10.11). Text from recalled facts, transcripts or pages never reaches the parser; only `/routine baru` text and Edit_Prompt replies do (10.12). The function never raises for any input string (Property 23).

**Engine** (`engine.py`).

```python
class RoutineEngine:
    async def tick(self) -> None
    async def start(self) -> None            # mark interrupted runs failed, run one tick
```

`tick(now)` does, in one pass and under a single `asyncio.Lock` (so the 30-second ticks never overlap):

1. `due = repo.due_routines(now)`: `status = 'active' AND next_run_at <= now`, oldest first.
2. For each routine, in one transaction (`repo.claim_occurrence`): re-read the row and check `next_run_at` still equals the value read; compute `late = now - due`; `decision = classify_lateness(kind, late)`; `INSERT OR IGNORE` into `routine_run(routine_id, scheduled_at)`; if the insert changed no row, stop (another tick already claimed it); update `next_run_at` to `next_occurrence(spec, max(now, due))` (or `status = 'done'` for `once`). The claim and the advance commit together, so a crash before commit leaves the occurrence due and a crash after commit leaves it claimed, never both and never neither.
3. A `run` or `run_late` decision enqueues `(routine, scheduled_at, late)` on the runner queue; `skip` records state `skipped`; `missed_notice` records `missed` and enqueues one notice.
4. Housekeeping on the same tick: expire sessions (`sweep_sessions`), purge drafts and prompts older than 24 hours, `capture_retry` older than 24 hours, `routine_run` rows older than 30 days, and `done` once-routines 7 days after their last run (Requirement 13.7).

At most one occurrence per routine is processed per tick, which gives "at most one at startup" (Requirement 19.4): only the oldest unrun occurrence is stored, and the next one is computed after `now`, so older missed occurrences are skipped by construction. The paused case needs no code: `Jeda` sets `next_run_at = NULL`, so the routine is never due; `Aktifkan` sets `next_run_at = next_occurrence(spec, now)` (Requirement 14.2), or refuses for an elapsed `once` (14.3).

`start()` marks every `routine_run` row left in state `claimed` by a previous process as `failed` with detail `interrupted`, without resending. This keeps "at most one result per occurrence" even when the crash happened after Telegram accepted the message; the cost is that a crash exactly between claim and send loses that one result.

**Runner** (`runner.py`). One worker task drains an `asyncio.Queue`, so routines run one at a time in due order, and an exception in one routine is caught, logged by type, recorded as `failed`, and does not stop the worker (Requirement 19.8).

| Kind | Behavior |
|---|---|
| `reminder` | Send `<b>{name}</b>` and the escaped purpose. No Router, no Hindsight (19.9). |
| `memory` | `retrieve_banks(purpose, reader, banks)` where banks are the discovered banks for `all` or the listed ones; no facts gives the "nothing found in the named banks" message; otherwise one Router call with the purpose as instruction and the facts as data; the body is cut to 12 lines with `limit_lines`; footer `Sumber:` from the banks actually used (19.10, 19.13). |
| `study` | Calls `send_scheduled_refresher` logic (Active Matkul, fallback to Semua Matkul, stores the quiz). A non-`sent` status sends one short notice with the routine name (19.11, 19.14). |
| `brief` | `build_morning_brief(settings=..., store=...)` and send; sources fail independently as before; no Router, no Hindsight (19.23). |

Common rules: a manual run adds `· manual` to the first line (15.1) and a late run adds `(terlambat)`; both are small `header_suffix` parameters added to `render_refresher` and `format_brief`. A manual run never touches `next_run_at`, `status`, the run log, `last_run_at` or `last_result` (15.2) and runs even when the routine is paused (15.3). An in-memory `running` set rejects a second **Jalankan Sekarang** with the "sedang berjalan" callback answer (15.5). A runner never writes to `notes/`, never writes to Hindsight and never opens or changes an Ask_Session (19.16). Telegram sends retry on `RetryAfter`, `TimedOut` and `NetworkError` up to 3 times within 5 minutes (waits of 15, 60 and 180 seconds, or the `retry_after` value capped at 60 seconds); `BadRequest` and `Forbidden` fail at once (19.15). HTML falls back to plain text with the existing `send_html_reply`.

**UI** (`ui.py`, `handlers.py`). Callback data, all ASCII and well under 64 bytes (the longest is `rt:ef:9223372036854775807:n`, 28 bytes):

| Data | Meaning |
|---|---|
| `rt:l` | show the list |
| `rt:o:<id>` | open the card |
| `rt:p:<id>` / `rt:a:<id>` | pause / activate |
| `rt:r:<id>` | run now |
| `rt:e:<id>` | edit menu |
| `rt:ef:<id>:<j\|p\|b\|n>` | edit schedule, prompt, banks, name |
| `rt:d:<id>` / `rt:dy:<id>` | ask delete / confirm delete |
| `rd:s:<draft>` / `rd:e:<draft>` / `rd:x:<draft>` | draft save, change, cancel (`<draft>` is 8 hex characters) |
| `cr:<message_id>` | **Coba lagi** |
| `aq:e:<sid8>` / `aq:n:<sid8>` / `aq:f` | end chat, save as note, save from a failure notice |
| `del:<message_id>`, `mk:...` | existing, unchanged |

`/routine` with no arguments lists routines (at most 4 lines each, ordered active by next occurrence, then paused, then done) with one numbered button per routine in rows of 3 (13.1 to 13.3); `/routine baru <teks>` builds a draft card (at most 8 lines) with **Simpan**, **Ubah** and **Batal** (10.1, 11.1). Every callback handler calls `query.answer()` first, then edits the same message (18.1, 34.6). A button for a deleted routine says so and refreshes the list (18.3). Edit_Prompts are sent with `ForceReply(input_field_placeholder=...)`, recorded in `routine_prompt`, valid for 60 minutes, and kept after an invalid reply (16.4). The edit menu shows **Jadwal** and **Nama** for every routine, **Prompt** for `reminder` and `memory`, and **Bank** for `memory` only (16.1). A successful edit recomputes `next_run_at` and sets a `done` once-routine back to `active` when the new time is in the future (16.6).

**Seed migration** (`seed.py`). `seed_default_routines(repo, settings, clock)` runs once at startup, after the schema migration and before the scheduler starts. For each of the two seeds, in a single `repo.transaction()`: if the setting `routine_seed_refresher_done` (or `routine_seed_brief_done`) is absent, insert the routine and the setting together.

| Seed | Name | Kind | Schedule | Initial status |
|---|---|---|---|---|
| refresher | `Refresher pagi` | `study` | weekly Monday to Friday at `STUDY_REFRESHER_TIME` (default 08:00), WITA | `active` if `STUDY_REFRESHER_ENABLED` (default true) else `paused` |
| brief | `Brief pagi` | `brief` | weekly Monday to Friday at `MORNING_BRIEF_TIME` (default 07:45), WITA | `active` if `MORNING_BRIEF_ENABLED` (default false) else `paused` |

The brief is created paused by default because the old job was off by default. It is created anyway so Budi can find it in `/routine` and switch it on. After the flag exists, the four variables are ignored. If one of them is still set in the environment, the bot logs one info line with the variable name (never the value) saying it is ignored and that `/routine` manages the schedule (Requirement 19.20). Deleting a seeded routine leaves its flag set, so it is never recreated (19.19); Budi can recreate one with `/routine baru ... refresher ...` or `... brief sistem ...` (10.13).

One behavior change to note for the README: before this feature, `STUDY_REFRESHER_ENABLED=false` had no effect because `build_scheduler` registered the job unconditionally. After the first start on v3 the flag decides the initial status, which matches its documented meaning.

`app/scheduler.py` (changed) registers only `health_monitor` (unchanged cron) and `routine_tick` (`IntervalTrigger(seconds=30)`, `max_instances=1`, `coalesce=True`). `refresher_job`, `brief_job`, `REFRESHER_JOB_ID` and `BRIEF_JOB_ID` are removed.

`app/main.py` (changed) startup order in `post_init`: store already migrated in `build_application`, then `purge_ask_data` (silent), then `seed_default_routines`, then `RoutineEngine.start()`, then `scheduler.start()`. `register_handlers` registers command handlers first, then callback handlers (`del:`, `mk:`, `rt:`, `rd:`, `aq:`, `cr:`), then the single `dispatch` message handler, then the unknown-command handler. `/help` text lists `/routine`, `/catat`, `/selesai`, voice, link and photo capture and the direct follow-up behavior in at most 25 lines (Requirement 29.3).

## Data Models

### Schema version 3

`PRAGMA user_version` moves from 2 to 3. Tables not listed here (`active_quiz`, `study_history`, `alert_state`, `key_cooldowns`, `ask_session`, `ask_turn`, `bot_setting`) are unchanged.

```sql
-- captured_messages: same columns and index, wider CHECK
CREATE TABLE captured_messages (
    tg_message_id  INTEGER PRIMARY KEY,
    rel_path       TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('text','link','forward','voice','photo')),
    preview        TEXT NOT NULL,
    captured_at    TEXT NOT NULL,
    deleted_at     TEXT
);
CREATE INDEX idx_captured_messages_captured_at ON captured_messages (captured_at);

-- ask_answer_message: three nullable columns added by ALTER TABLE ... ADD COLUMN
--   bank_id TEXT              fixed bank of the original /ask, for reopen (Req 23.4)
--   turn_seq INTEGER          the Turn this message belongs to (Req 24.3)
--   question_message_id INTEGER  Telegram id of the user's message that produced the answer

CREATE TABLE routine (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,          -- AUTOINCREMENT: ids are never reused (Req 9.1)
    name           TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    kind           TEXT NOT NULL CHECK (kind IN ('reminder','memory','study','brief')),
    sched_kind     TEXT NOT NULL CHECK (sched_kind IN ('once','daily','weekly')),
    sched_tz       TEXT NOT NULL,                              -- IANA name
    sched_time     TEXT NOT NULL CHECK (sched_time GLOB '[0-2][0-9]:[0-5][0-9]'),
    sched_date     TEXT,                                       -- 'YYYY-MM-DD', once only
    sched_weekdays INTEGER NOT NULL DEFAULT 0 CHECK (sched_weekdays BETWEEN 0 AND 127),  -- bit 0 = Monday
    purpose        TEXT NOT NULL DEFAULT '' CHECK (length(purpose) <= 1000),
    bank_scope     TEXT NOT NULL CHECK (bank_scope IN ('all','list','none')),
    banks          TEXT NOT NULL DEFAULT '[]',                 -- JSON array of bank ids when scope = 'list'
    status         TEXT NOT NULL CHECK (status IN ('active','paused','done')),
    next_run_at    INTEGER,                                    -- UTC epoch seconds; NULL unless active
    last_run_at    INTEGER,
    last_result    TEXT CHECK (last_result IN ('ok','failed','skipped','missed')),
    created_at     INTEGER NOT NULL,
    updated_at     INTEGER NOT NULL,
    CHECK ((sched_kind = 'once') = (sched_date IS NOT NULL)),
    CHECK ((sched_kind = 'weekly') = (sched_weekdays != 0)),
    CHECK (status != 'active' OR next_run_at IS NOT NULL)
);
CREATE INDEX idx_routine_due ON routine (status, next_run_at);

-- One row per scheduled occurrence: the idempotency record (Req 19.3)
CREATE TABLE routine_run (
    routine_id    INTEGER NOT NULL REFERENCES routine(id) ON DELETE CASCADE,
    scheduled_at  INTEGER NOT NULL,
    state         TEXT NOT NULL CHECK (state IN ('claimed','sent','failed','skipped','missed')),
    late_seconds  INTEGER NOT NULL DEFAULT 0,
    claimed_at    INTEGER NOT NULL,
    finished_at   INTEGER,
    detail        TEXT,                                        -- short code such as 'interrupted', never row content
    PRIMARY KEY (routine_id, scheduled_at)
) WITHOUT ROWID;

CREATE TABLE routine_draft (
    id               TEXT PRIMARY KEY,                         -- 8 hex characters
    payload          TEXT NOT NULL,                            -- JSON, see below
    card_message_id  INTEGER,
    state            TEXT NOT NULL CHECK (state IN ('open','saved','cancelled')),
    routine_id       INTEGER,                                  -- set when saved, so a second Simpan answers "sudah tersimpan"
    created_at       INTEGER NOT NULL,
    updated_at       INTEGER NOT NULL
);

CREATE TABLE routine_prompt (                                  -- Edit_Prompts (Req 11.5, 16.2)
    message_id  INTEGER PRIMARY KEY,                           -- id of the bot's prompt message
    target_kind TEXT NOT NULL CHECK (target_kind IN ('draft','routine')),
    target_id   TEXT NOT NULL,
    field       TEXT NOT NULL CHECK (field IN ('desc','schedule','purpose','banks','name')),
    created_at  INTEGER NOT NULL
);

CREATE TABLE capture_retry (                                   -- Req 7.2: only these fields are kept
    message_id          INTEGER PRIMARY KEY,
    media_kind          TEXT NOT NULL CHECK (media_kind IN ('voice','audio','photo')),
    file_id             TEXT NOT NULL,
    caption             TEXT,
    progress_message_id INTEGER,
    created_at          INTEGER NOT NULL
);
```

`bot_setting` gains two keys: `routine_seed_refresher_done` and `routine_seed_brief_done` (value `1`).

Validity windows are checked in code, not in SQL: a draft or prompt is valid for 60 minutes after `created_at` (`updated_at` for a re-parsed draft), and kept for 24 hours so an expired button or reply can say "kedaluwarsa" (Requirements 11.7, 16.7).

Draft payload (`routine_draft.payload`), also the shape returned by the parser:

```json
{"name": "Briefing proyek aktif", "kind": "memory",
 "schedule": {"kind": "daily", "tz": "Asia/Makassar", "time": "08:00", "date": null, "weekdays": []},
 "purpose": "kasih briefing proyek aktif",
 "scope": {"kind": "list", "banks": ["personal", "quiz-gamma"]}}
```

### Migration v2 to v3

Run by `Store._migrate()` only when `user_version` is below 3 and the database is not empty.

1. Backup: copy the database with the `sqlite3.Connection.backup` API to `bot.db.pre-v3.bak` in the same `/state` directory (skipped if that file already exists). The backup is the safety net for the one irreversible change.
2. `PRAGMA foreign_keys = OFF` (a no-op inside a transaction, so it runs first).
3. `BEGIN IMMEDIATE`.
4. Create `captured_messages_new` with the wider CHECK, `INSERT INTO captured_messages_new SELECT ... FROM captured_messages`, compare row counts (a mismatch rolls back), `DROP TABLE captured_messages`, `ALTER TABLE captured_messages_new RENAME TO captured_messages`, recreate `idx_captured_messages_captured_at`. The order follows the SQLite procedure; the old table is never renamed first.
5. `CREATE TABLE IF NOT EXISTS` for the five new tables and the index. For each of the three `ask_answer_message` columns, run `ALTER TABLE ADD COLUMN` only if `PRAGMA table_info` does not list it.
6. `PRAGMA user_version = 3`, then `COMMIT`.
7. `PRAGMA foreign_keys = ON`.

Any exception in steps 3 to 6 rolls back, so the database stays at version 2. The step name goes to the log (never row content) and `MigrationError` aborts startup. Running the migration twice is a no-op because step 6 moved the version, and every statement is also guarded, so a database that was half-migrated by a manual edit does not break.

### In-memory records

```python
@dataclass(frozen=True, slots=True)
class AnswerRecord:      message_id: int; session_id: str; bank_id: str | None; turn_seq: int | None; question_message_id: int | None
@dataclass(frozen=True, slots=True)
class ExpiredSession:    last_message_id: int | None
@dataclass(frozen=True, slots=True)
class CaptureOutcome:    status: Literal["saved","already","failed","skipped"]; rel_path: str | None; reason: str | None
@dataclass(frozen=True, slots=True)
class FetchResult:       final_url: str; content_type: str; body: bytes; truncated: bool
@dataclass(frozen=True, slots=True)
class PageContent:       title: str; description: str; text: str; looks_js_only: bool
@dataclass(frozen=True, slots=True)
class MediaRef:          kind: Literal["voice","audio","photo"]; file_id: str; file_size: int | None; duration: int | None; caption: str | None
```

### Time and identifier conventions

| Item | Convention |
|---|---|
| Instants in SQLite | UTC epoch seconds (`INTEGER`). Existing tables keep their WITA ISO strings. |
| Local wall time of a routine | `sched_time` and `sched_date` with `sched_tz`; never stored as a UTC instant, so a zone rule change cannot silently move a schedule. |
| Weekdays | bitmask, bit 0 Monday, so `Senin–Jumat` is `0b0011111` (31). |
| Routine id | `AUTOINCREMENT` integer. |
| Draft id | 8 hex characters from `secrets.token_hex(4)`. |
| Session id in callback data | first 8 hex characters of `ask_session.session_id`. |
| Capture key | Telegram `message_id`, as today; the note path stays `notes/YYYY/YYYY-MM-DD-HHMM-tg<id>.md`. |

### Example notes

Voice (`kind: voice`):

```markdown
---
source: telegram
tg_message_id: 1042
captured_at: 2026-07-22T09:31:07+08:00
kind: voice
tags: [telegram, capture]
duration_s: 42
transcript_status: "cleaned"
---

## Catatan
Besok aku mau cek deployment staging, lalu update dokumen API.

## Transkrip mentah
besok aku mau eh cek deployment staging terus update dokumen api
```

Link (`kind: link`, partial fetch):

```markdown
---
source: telegram
tg_message_id: 1050
captured_at: 2026-07-22T10:02:44+08:00
kind: link
tags: [telegram, capture]
source_url: "https://example.com/post"
title: "Contoh artikel"
fetch_status: "partial"
---

baca ini nanti https://example.com/post

## Tautan
- https://example.com/post

## Deskripsi (meta)
Contoh deskripsi dari tag meta halaman.
```

A partial note has no summary and no excerpt, because the page text is not available (Requirement 4.12).

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system-essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

PBT fits this feature because the core is pure functions over large input spaces: the router, the schedule parser and formatter, the next-occurrence computation, the URL guard, text and HTML cleaning, note rendering, and the idempotent claim logic. It does not fit the Telegram, OpenRouter and web edges; those get example tests with fakes.

After the prework, the testable criteria were reviewed for redundancy. They were merged as follows: the six routing criteria that restate Requirement 20 became three properties (totality, session dependence, precedence); the length-bound criteria (3.5, 4.2, 5.4, 6.1, 19.12, 21.4, 34.2) became one "bounded output" property; escaping criteria (6.5, 13.6, 30.6) became one property; the lateness and exactly-once criteria stay separate because one is a pure function and the other is a stateful simulation; the migration criteria 32.1 to 32.4 became one property; criteria that only restate another property (22.3, 25.6, 24.7, 26.5, 17.5, 23.1, 23.7) are listed under the property that already covers them. Criteria about documentation, resource ceilings, architecture, and the meta-requirements of Requirement 33 are covered by examples, smoke tests or manual checks, not by properties.

### Property 1: Routing is total, deterministic and matches the rule table

*For any* `MessageFacts` value (any message kind, slash flag, forward flag, URL-only flag, reply target and session state), `decide_route` returns exactly one member of `Route`, returns the same member when called again, and equals the result of a reference implementation written as the ordered rule table of Requirement 20.1.

**Validates: Requirements 20.1, 20.6, 20.7**

### Property 2: Plain messages follow the session state, everything else does not

*For any* `MessageFacts` value `f`, the route of `f` with `session_active` set to true equals the route of `f` with `session_active` set to false, unless `f` is plain text with no reply, not forwarded and not URL-only; for such `f` the route is `FOLLOWUP` when the session is active and `CAPTURE` when it is not. In particular a voice, audio, photo, forwarded or URL-only message is routed to `CAPTURE` in both states, and a plain message never produces `FOLLOWUP` or `REOPEN` without an active session or a reply to a recorded answer.

**Validates: Requirements 20.2, 20.3, 22.3, 25.6**

### Property 3: Command and reply precedence, captions are never questions

*For any* `MessageFacts` value: text that starts with `/` routes to `COMMAND` whatever else is set; otherwise a text reply to the active quiz routes to `QUIZ_ANSWER`, then a text reply to a known Edit_Prompt to `ROUTINE_INPUT`, then a reply to an active answer to `FOLLOWUP` and to an ended answer to `REOPEN`; a text reply to any other message routes to `CAPTURE`; and any value whose kind is a voice, audio, photo, image document or caption-only message routes to `CAPTURE` and never to `FOLLOWUP`, `REOPEN`, `QUIZ_ANSWER` or `ROUTINE_INPUT`.

**Validates: Requirements 20.4, 20.5, 23.1, 23.7, 27.1, 27.2, 16.5**

### Property 4: One shared activity function with an inclusive boundary

*For any* last-activity time, current time and idle limit in minutes, `session_is_active` equals the negation of `is_expired`, is true when the elapsed time is at most the limit (the boundary is inclusive), and once false stays false for every later time.

**Validates: Requirements 28.3, 28.4**

### Property 5: Settings validation names the variable and never the value

*For any* environment mapping, an integer inside the documented range of each new or changed numeric variable (`FOLLOWUP_IDLE_MINUTES` 1 to 240, `CAPTURE_*`) is accepted and used as given; an unset variable yields its default (15 for `FOLLOWUP_IDLE_MINUTES`); any other string raises `ConfigError` whose text contains the variable name and does not contain the offending value.

**Validates: Requirements 28.1, 28.2, 28.5, 31.1, 31.8**

### Property 6: URL extraction and URL-only detection

*For any* text, `extract_urls` returns only strings that start with `http://` or `https://` (a bare `www.` host is normalized to `https://`), contain no trailing sentence punctuation, appear in the order of the text, and `is_url_only(text)` is true exactly when removing every extracted URL leaves only whitespace and at least one URL was found.

**Validates: Requirements 4.1, 4.4, 20.3**

### Property 7: The URL guard accepts only public http and https targets

*For any* URL and any fake resolver answer: a URL with a scheme other than `http` or `https`, a port other than 80 or 443, or userinfo is rejected; a URL whose host resolves to a set of addresses in which at least one is loopback, private, link-local, unique-local, carrier-grade NAT, multicast, unspecified, reserved, documentation, IPv4-mapped or NAT64 form of such an address is rejected; a URL with an allowed scheme and port whose every resolved address is public is accepted.

**Validates: Requirements 4.5, 4.6**

### Property 8: Fetching never reaches an unsafe hop and never exceeds its limits

*For any* redirect chain served by a mock transport, if any hop violates Property 7 or the chain has more than 5 redirects, `LinkReader.fetch` fails and the transport records no request to the violating hop; for any response body and byte cap, the number of body bytes returned is at most the cap and `truncated` is true exactly when the body was longer; a content type outside `text/html`, `application/xhtml+xml` and `text/plain` is rejected.

**Validates: Requirements 4.7, 4.8**

### Property 9: HTML extraction is clean, and the fetch status follows the text length

*For any* HTML document, `parse_html` returns text with no tag markup, no `script`, `style` or `noscript` content, single-spaced lines, and a one-line title and description; `normalize_text` is idempotent; and the derived status is `ok` when the text has at least 200 characters, `partial` when it is shorter but a title or description exists, and `failed` otherwise.

**Validates: Requirements 4.2, 4.12**

### Property 10: Rendered outputs stay within their bounds

*For any* inputs: `excerpt(text, n)` has at most `n` characters and is a prefix of the normalized text; a summary cut to 600 characters, a voice preview cut to 140, `limit_sentences(text, 3)` and `limit_lines(text, n)` never exceed their bounds and never reorder content; `fit_confirmation` returns at most 3 lines and 400 characters after HTML escaping and still contains the saved path; and the no-facts bank list names at most 5 banks followed by `dan N lainnya` for the rest.

**Validates: Requirements 3.5, 4.2, 5.4, 6.1, 19.12, 21.4, 34.2**

### Property 11: Transcript cleanup falls back to the raw text

*For any* raw transcript and any cleanup result (missing, empty, or of any length), `accept_cleanup` returns the cleaned text only when it is non-empty and not longer than `1.5 * len(raw) + 40`; otherwise it returns `None` and the note uses the raw transcript with `transcript_status: raw`.

**Validates: Requirements 3.3, 3.4**

### Property 12: Notes render, parse back and stay inside the vault

*For any* message id, capture time, kind and body, `build_rel_path` yields `YYYY/YYYY-MM-DD-HHMM-tg<id>.md` that passes `safe_path`; `render_note` starts with frontmatter whose parsed `source`, `tg_message_id`, `captured_at` and `kind` equal the inputs; no frontmatter value contains a line break, even when titles or descriptions contain `---`, quotes or newlines; the body contains the user's own text unchanged; and no Router or provider output is ever used to build the path.

**Validates: Requirements 1.1, 1.2, 2.1, 4.2, 30.5**

### Property 13: Capturing the same message twice changes nothing

*For any* message id and content of any kind, capturing it a second time leaves exactly one note file and one `captured_messages` row, makes zero provider calls, and reports that the note is already saved; this includes a redelivered update, a repeated `/catat` and a second tap on **Simpan sebagai Catatan**.

**Validates: Requirements 1.4, 24.4, 26.5**

### Property 14: Empty derived text saves nothing

*For any* input whose derived note body is empty or whitespace after normalization (an empty transcript, an empty `/catat`, an empty page with no title), no file and no row are created and the Bot replies with a notice.

**Validates: Requirements 1.7, 3.7, 26.3**

### Property 15: Media pre-checks accept exactly the allowed inputs and send audio unchanged

*For any* audio duration and size, the pre-check accepts if and only if the duration is at most `CAPTURE_AUDIO_MAX_SECONDS` and the size is at most `CAPTURE_AUDIO_MAX_BYTES`; for any list of photo sizes, `pick_photo_size` returns the largest entry within `CAPTURE_IMAGE_MAX_BYTES` or `None`; an image document is accepted if and only if its type is `image/jpeg`, `image/png` or `image/webp` and its size is within the cap; and for any audio bytes the multipart request built for transcription carries exactly those bytes under a filename ending in `.ogg` for OGG input.

**Validates: Requirements 3.6, 3.9, 5.2, 5.3, 5.8**

### Property 16: Capture concurrency is bounded and FIFO

*For any* number of submitted capture tasks with arbitrary durations, the number of tasks running at the same time never exceeds `CAPTURE_CONCURRENCY`, tasks start in submission order, and a task whose key is already in flight is not started twice.

**Validates: Requirements 8.1, 5.9**

### Property 17: Untrusted text never produces markup

*For any* string used as a transcript, page title or text, image text, caption, routine name or purpose, the escaped form contains no `<` or `>`, unescaping it returns the original string, and every card, list entry and confirmation built from it contains only the tags the Bot itself writes (`b`, `i`, `code`).

**Validates: Requirements 6.5, 13.6, 30.6**

### Property 18: Failures show fixed texts and leak nothing

*For any* provider or Telegram exception text, including text that contains an API key, a URL or a Telegram file path, the reply sent to The user is one of the constants in `app/texts.py`, and the captured log output contains neither the exception text, the key, the URL, nor any message content.

**Validates: Requirements 7.1, 30.2, 30.3**

### Property 19: Routine validation matches the rules

*For any* combination of name, kind, schedule, purpose and bank scope, `validate_routine` accepts it if and only if the name has 1 to 60 characters, the purpose has at most 1000, a `reminder` has scope `none` and a non-empty purpose, a `memory` routine has a non-empty purpose and scope `all` or at least one valid bank id, a `study` or `brief` routine has an empty purpose and scope `none`, and a `weekly` schedule has a non-empty weekday set.

**Validates: Requirements 9.1, 9.3, 9.4, 9.5, 9.10**

### Property 20: Stored routines round trip

*For any* valid routine, writing it to the Store and reading it back, also after closing and reopening the database file, returns an equal routine.

**Validates: Requirements 9.2, 9.8**

### Property 21: Routine ids are never reused and the limit holds

*For any* sequence of create, delete and complete operations, every new routine id is greater than every id issued before, and the number of routines that are not `done` never exceeds 20; the 21st create is refused.

**Validates: Requirements 9.1, 9.7**

### Property 22: Schedule text round trips

*For any* valid `ScheduleSpec` (kinds `once`, `daily`, `weekly`, any non-empty weekday subset, any minute of the day, any supported zone, and a `once` date not before the formatting time), parsing the text produced by `format_schedule` returns an equal spec, and the text contains the repeat pattern, the time as 24-hour `HH:MM` and the zone abbreviation.

**Validates: Requirements 12.1, 12.3**

### Property 23: The parser is total and every draft is valid

*For any* input string and any set of known banks, `parse_routine_text` returns a result without raising; every returned `Draft` passes `validate_routine`; a text with no determinable time or no repeat pattern returns `NeedsHelp`; and for any JSON reply of the Router, an invalid or out-of-range reply produces `NeedsHelp` while a valid reply produces a valid draft.

**Validates: Requirements 9.9, 10.1, 10.7, 10.10**

### Property 24: Parser semantics for zones, relative days, banks and kinds

*For any* time of day, zone token and current instant: the resulting zone is the mapped IANA zone (`Asia/Makassar` when no token is given); `hari ini`, `besok` and `lusa` resolve to the local date of the current instant in that zone plus 0, 1 and 2 days; a `once` time not later than the current instant returns `PastTime`; a bank list with an unknown name returns `UnknownBank` naming it; a `memory` text without a bank phrase has scope `all`; the whole word `refresher` selects `study` and the phrase `brief sistem` selects `brief`, while the word `briefing` alone selects neither; and the three PRD sentences parse to the drafts listed in Requirement 10.3.

**Validates: Requirements 10.2, 10.3, 10.4, 10.5, 10.6, 10.8, 10.9, 10.13, 10.14**

### Property 25: Next occurrence is correct, minimal and zone-based

*For any* valid schedule, any instant `after`, and any `TZ` environment value of the process, `next_occurrence(spec, after)` is strictly later than `after`, falls on an allowed weekday in the schedule zone, has the schedule's wall time (a time inside a DST gap resolves to the first valid instant after the gap), and no allowed local date-time resolves to an instant in `(after, result)`; for an elapsed `once` it returns `None`.

**Validates: Requirements 14.2, 19.6, 19.7**

### Property 26: Relative day labels

*For any* current instant, target instant and zone, the label is `Hari ini` when the local dates are equal, `Besok` when the target is one day later, and otherwise the weekday and date, always computed in the routine's zone.

**Validates: Requirements 12.4**

### Property 27: The lateness policy

*For any* routine kind and lateness in seconds, `classify_lateness` returns `run` or `run_late` for a recurring routine exactly when the lateness is at most 900, `skip` otherwise, and for a `once` routine returns `run_late` with the `terlambat` marker when the lateness is at most 86400 and `missed_notice` otherwise; lateness of 60 seconds or less is never marked late.

**Validates: Requirements 19.4, 19.5**

### Property 28: Occurrences are sent exactly once across ticks and restarts

*For any* set of routines, any increasing sequence of tick times (gaps of 1 to 40 seconds while running, arbitrary downtime between runs) and any set of restarts, where a restart discards all in-memory state and builds a new engine on the same database, each `(routine, scheduled time)` is sent at most once; every occurrence whose lateness at some tick is within its grace window is sent exactly once; after a recurring routine runs, its stored next occurrence is the first occurrence after the current time; a `once` routine becomes `done` after it is sent; a paused routine is never claimed; and an occurrence is started within 60 seconds of its time whenever ticks keep a gap of at most 30 seconds.

**Validates: Requirements 14.1, 19.1, 19.2, 19.3, 19.4, 19.5, 19.6**

### Property 29: Pause, resume and manual runs

*For any* routine, pausing twice or activating twice equals doing it once; activating a paused routine sets the next occurrence strictly after the current time and runs nothing that was missed during the pause; and a manual run, whatever the status, leaves the routine row, its next occurrence, its status and its run log exactly as they were.

**Validates: Requirements 14.2, 14.4, 15.2**

### Property 30: One routine's failure does not stop the others, and Telegram retries are bounded

*For any* queue of due routines where each run succeeds or fails with a random error, the runner processes them one at a time in due order and every routine after a failure still runs; for any number of consecutive temporary Telegram errors the runner sends at most 4 attempts (the first plus 3 retries) within a total wait of at most 300 seconds, and records the occurrence as failed afterwards.

**Validates: Requirements 19.8, 19.15**

### Property 31: Seeding is idempotent and independent of later environment values

*For any* values of `STUDY_REFRESHER_ENABLED`, `STUDY_REFRESHER_TIME`, `MORNING_BRIEF_ENABLED` and `MORNING_BRIEF_TIME` at the first start, and any later values and any number of restarts and deletions, exactly one `Refresher pagi` and one `Brief pagi` routine are created at the first start with the status and time derived from the first-start values; later starts never create, change, pause or resume them; and a deleted one is never recreated.

**Validates: Requirements 17.5, 19.17, 19.18, 19.19**

### Property 32: Drafts save once and expire at 60 minutes

*For any* draft and any number `n >= 1` of **Simpan** taps, exactly one routine is created; a button tap at 60 minutes or less after the last update is accepted, and a tap later than that creates nothing and answers with the expired notice, also after the database is closed and reopened.

**Validates: Requirements 11.3, 11.6, 11.7**

### Property 33: Valid edits apply, invalid edits change nothing

*For any* routine and any new value for a field, a valid value (schedule, prompt, banks, name) produces a routine equal to the old one with only that field changed and the next occurrence recomputed (and a `done` once-routine with a future time becomes `active`), while an invalid value leaves the routine row unchanged and the Edit_Prompt row in place.

**Validates: Requirements 16.3, 16.4, 16.6**

### Property 34: Lists, cards and keyboards fit the mobile layout

*For any* set of routines, the list orders active routines by next occurrence ascending, then paused, then done; each list entry has at most 4 lines and each routine card and draft card at most 8 lines; and every generated keyboard has at most 3 buttons per row and labels of at most 20 characters, except the label **Simpan sebagai Catatan**, which sits alone in its row.

**Validates: Requirements 11.1, 13.1, 13.2, 34.5**

### Property 35: Callback data fits in 64 bytes

*For any* routine id, draft id, message id, session id prefix and edit field in their domains, every callback data string built by the Bot is at most 64 bytes of ASCII and parses back to the values it was built from.

**Validates: Requirements 18.2, 24.7**

### Property 36: Reopening carries the bank and leaves exactly one session

*For any* prior state (no session, an active session, an ended session), stored bank id (or none) and Reply_Context, a successful reopen leaves exactly one Ask_Session, whose bank equals the stored bank id, whose seed text is the Reply_Context cut to at most 1500 characters, and the reply is not saved as a note; a failed reopen leaves the prior state unchanged, and so does a failed `/ask`.

**Validates: Requirements 21.3, 23.2, 23.3, 23.4**

### Property 37: Session expiry sends at most one notice, within 60 seconds

*For any* idle limit, tick spacing of at most 30 seconds and any interleaving of `/selesai`, **Akhiri Obrolan**, a new `/ask` and the passing of time, a session that expires produces exactly one silent notice and one button removal within 60 seconds of its expiry, a session that was ended or replaced first produces no notice, and a startup that finds an expired session deletes it without a notice.

**Validates: Requirements 25.3, 25.4, 25.5**

### Property 38: Buttons of an old session cannot act on the current one

*For any* current session and any button carrying a different session id prefix, the callback changes nothing, answers that the conversation is over, and leaves the current session and its `last_active_at` as they were.

**Validates: Requirements 24.5**

### Property 39: `/catat` keeps the user's text

*For any* text after `/catat` or `/catat@bot`, including multiple lines, the saved body equals the text with only its outer whitespace removed and no command word; an empty or whitespace-only text yields the usage reply and saves nothing; and the session, its turns and its `last_active_at` are unchanged.

**Validates: Requirements 26.1, 26.2, 26.3, 26.4**

### Property 40: Retention windows

*For any* record age, drafts, prompts and capture retry records are kept for at most 24 hours and expire for use after 60 minutes (drafts and prompts) or 24 hours (retries); answer message ids are kept for 30 days and not longer; a `done` once-routine is removed 7 days after its last run and not before; run-log rows older than 30 days are removed.

**Validates: Requirements 7.2, 13.7, 25.7**

### Property 41: Telegram messages are split without breaking tags

*For any* HTML text built by the Bot, every chunk is at most 4096 characters, every chunk has balanced tags, and the concatenated plain text of the chunks equals the plain text of the input.

**Validates: Requirements 19.12, 34.3**

### Property 42: The v3 migration keeps every row and is idempotent

*For any* version 2 database content (captured messages of kinds `text`, `link`, `forward`, active quiz, study history, alert state, ask session, turns, answer messages, settings), after the migration every row of every table equals the row before, `captured_messages` accepts the kinds `text`, `link`, `forward`, `voice` and `photo` and rejects any other kind, the index exists, and running the migration again leaves the data and the version unchanged.

**Validates: Requirements 32.1, 32.2, 32.3, 32.4**

## Error Handling

All user-facing texts are constants in `app/texts.py`, in casual Indonesian. No handler shows exception text, keys, provider URLs or Telegram file URLs (Requirements 7.1, 30.3). Log lines carry error types, ids, counts and durations only (30.2). Exceptions from `httpx` can include the Telegram file URL, which holds the bot token, so no handler logs `str(exc)` or `exc_info` for capture and download errors; the existing `RedactionFilter` is the second line of defense.

| Situation | Behavior |
|---|---|
| Transcriber or vision model list empty | Voice or photo replies "fitur ini belum diatur"; text and links still work (7.8). |
| Provider 429, 5xx, timeout, network error | Router cools the key, tries the next key and model; when all fail the user sees the failed-step notice and **Coba lagi** if no note was saved (7.1, 7.2). |
| Provider 400 for a model (format not accepted) | Next model; if all reject, same as above. The log line names the model and HTTP status only. |
| Audio or image over the limits | One sentence with the limit; no download, no provider call, no retry button (3.6, 5.8). |
| Telegram `getFile` fails or the file is above Telegram's 20 MB download limit | Treated as a failed download: failure notice with **Coba lagi** (the caps are below 20 MB, so this is a transient error). |
| Empty transcript or empty derived text | "Nggak ada suara terdeteksi" or "nggak ada yang bisa disimpan"; no note (1.7, 3.7). |
| Cleanup or summary call fails | Note is saved with the raw transcript or the excerpt only, and the confirmation says so (3.4, 4.3). |
| URL unsafe, blocked, timed out, wrong content type, network error | `kind: link` note with `fetch_status: failed` and one sentence naming the reason (4.9). JavaScript-only page: `partial` with title and meta description (4.12). |
| Note write fails | Existing write-failed notice; no `captured_messages` row (7.6). |
| Unexpected exception in a capture task | The task is wrapped, logs the type, edits the progress message to the existing internal-error text, and releases the in-flight key (7.7). |
| Duplicate update or double tap | "Sudah tersimpan" or "sedang diproses"; no second file (1.4, 7.4). |
| Capture takes more than 120 seconds | `asyncio.timeout(120)` cancels the task and it is treated as an unavailable provider (7.5). |
| Telegram flood control on bursts (an album of photos sends several progress messages at once) | The send helpers retry once after `retry_after` (capped at 30 seconds), because Telegram allows about one message per second per chat and answers 429 with `retry_after` ([FAQ](https://core.telegram.org/bots/faq)). Callback answers are never delayed. |
| `/routine baru` cannot be parsed | Short usage text with two examples; nothing is created (10.7). |
| Unknown bank in a routine text | The text names the bank and lists the available banks; no card (10.8). |
| Router unavailable while parsing | AI-unavailable notice; nothing created (10.11). |
| Draft, prompt or button expired or missing | Callback answer or reply says "kedaluwarsa"; nothing changes (11.7, 16.7, 18.3). |
| Routine reached 20 | Refusal that asks Budi to delete one first (9.7). |
| Run fails (Hindsight, Router, empty material) | One short notice with the routine name and no raw error; occurrence recorded `failed`; the next occurrence stays scheduled (19.14). |
| Telegram rejects a routine result | Retry up to 3 times within 5 minutes, then `failed` (19.15). |
| Process restarts during a run | The occurrence stays `claimed` in the log; at start it is marked `failed` (`interrupted`) and is not sent again. One result is lost in that rare window, which is the price of "never twice". |
| System clock jumps backwards | Nothing is due until the clock catches up; no duplicate can occur because the run log key is the scheduled time. A jump forwards is handled by the grace policy. |
| `FOLLOWUP_*` or `CAPTURE_*` value invalid | Exit code 2 at startup, log line names the variable (5.5, 31.1). |
| Schema migration fails | Transaction rolls back, log names the step, startup aborts with a non-zero exit; the pre-migration backup file stays next to `bot.db` (32.5). |
| Callback from an old session or deleted routine | Answer the callback, change nothing, refresh the list when relevant (18.3, 24.5). |
| Message from any user other than Budi | Dropped silently by the existing gate at handler group -1 (30.1). |

## Testing Strategy

**Approach.** Two layers that complement each other. Property tests (Hypothesis, already in `requirements-dev.txt`) cover the 42 properties above. Example tests with fakes cover specific flows, failure paths, wiring and the criteria that are not universal. No test uses the network, DNS, Telegram, OpenRouter, Hindsight or the real clock (Requirement 33.1).

**Library and configuration.**

- Hypothesis is the only property-testing library; nothing is written from scratch.
- A `tests/conftest.py` profile sets `max_examples=100` (never lower), `deadline=None`, and suppresses `HealthCheck.too_slow` for the simulation tests. Tests that need a temporary directory create it inside the test body, not as a function-scoped fixture.
- Every property test carries a comment in this form and implements exactly one property: `# Feature: daily-capture-routines-natural-ask, Property N: <property text>`.

**Fakes and generators.**

| Helper | Purpose |
|---|---|
| `FakeClock` | Settable UTC time; the only time source in new code. |
| `FakeBot`, `FakeMessage`, `FakeQuery` | Record `send_message`, `edit_message_text`, `edit_message_reply_markup`, `answer`, with switches to raise `RetryAfter`, `TimedOut`, `BadRequest`. |
| `FakeTranscriber`, `FakeVision`, `FakeRouter` | Return canned results or raise `AIUnavailable`; count calls. |
| `FakeResolver` | Maps host to a list of addresses, including IPv4-mapped and NAT64 forms. |
| `httpx.MockTransport` | Serves pages and redirect chains and records every request (so tests can prove no request reached an unsafe hop). |
| `Store(":memory:")` and file stores in a temp dir | Round trips, reopen tests, migration fixtures. |
| Strategies | `st_message_facts`, `st_schedule_spec` (curated zones: Asia/Jakarta, Asia/Makassar, Asia/Jayapura, UTC, America/New_York, Europe/London, Australia/Lord_Howe, Asia/Kolkata; years 2024 to 2035 so exotic one-off calendar changes do not apply), `st_routine`, `st_html`, `st_redirect_chain`, `st_ip` (drawn from the blocked ranges and from public ranges), `st_v2_database`. |

**Property test files** (each covers the properties named):

| File | Properties |
|---|---|
| `tests/test_routing.py` | 1, 2, 3 (plus an exhaustive product test over the facts domain) |
| `tests/test_session_logic.py` | 4, 36, 37, 38, 40 (answer ids) |
| `tests/test_config_capture.py` | 5 |
| `tests/test_cleaning.py` | 6, 9, 10, 11, 14 |
| `tests/test_url_guard.py` | 7, 8 |
| `tests/test_notes.py` | 12, 17 |
| `tests/test_capture_service.py` | 13, 15, 16, 18, 39 |
| `tests/test_routine_model.py` | 19, 20, 21 |
| `tests/test_schedule.py` | 22, 25, 26, 27 |
| `tests/test_routine_parser.py` | 23, 24 |
| `tests/test_routine_engine.py` | 28, 29, 30, 32, 33, 40 (drafts, prompts, done routines) |
| `tests/test_seed.py` | 31 |
| `tests/test_routine_ui.py` | 34, 35, 41 |
| `tests/test_migration.py` | 42 |

Property 25 uses an independent reference (enumerate candidate local dates and resolve them separately) to check minimality. Property 28 is a stateful simulation: it drives `RoutineEngine.tick` with a `FakeClock`, a recording runner and engines rebuilt from the same database file to model restarts.

**Example and integration tests** (one or a few concrete cases each):

- Routing collisions of Requirement 20 through the real `dispatch` handler with fake updates.
- The three PRD sentences of Requirement 10.3, and `besok` across midnight in WIB, WITA and WIT.
- Each capture failure path of Requirement 7: provider missing, 429, timeout, 120-second cap, write failure, duplicate update, **Coba lagi** including the double tap.
- Voice, link (ok, partial, failed) and photo (ok, failed with caption, failed without caption) end to end with fakes, including the progress-then-edit sequence and the fallback to a new message.
- Single-call accounting: one transcription and one cleanup per voice note, one vision call per photo.
- `/routine` flows: draft, **Simpan**, **Ubah** with an Edit_Prompt reply, **Batal**, list, pause, resume, run now (manual label), edit each field, delete with confirmation, stale button, 20-routine limit.
- Seed: created once across two restarts, status from the flags, not recreated after deletion, `build_scheduler` registers exactly the health job and the tick job.
- Ask: first-answer hint appears once and is at most 100 characters; buttons only on the last chunk and removed from the previous answer; **Akhiri Obrolan** and `/selesai` use `disable_notification=True`; **Simpan sebagai Catatan** saves the question and leaves `last_active_at` unchanged; timeout sweep.
- Config: `FOLLOWUP_IDLE_MINUTES` default 15, `.env.example` parses and holds 15, `/help` has at most 25 lines and mentions the new features.
- Memory proxy: with `tracemalloc`, a 10 MiB audio capture and a 5 MiB photo capture through fake providers and a recording transport stay under 40 MiB of peak Python allocations each, and the buffers are freed afterwards. This is a proxy for the 150 MiB limit, not a replacement for the manual check.
- Migration: a checked-in version 2 database fixture upgrades to version 3 without loss; a failure injected at each step leaves version 2 and the original rows; the backup file exists after a successful run.

**Superseded tests to change** (Requirement 29.4): `tests/test_routing_followup.py` (plain text during a session now follows up; reply to an ended answer reopens), `tests/test_followup.py` (the ended notice moves to the empty Reply_Context case), `tests/test_properties_followup.py` (default 15 instead of 30; the filter-based routing properties are replaced by Properties 1 to 3), `tests/test_store_followup.py` (an expired session is no longer deleted by a read), `tests/test_scheduler.py` (job ids are the health job and the routine tick), `tests/test_capture.py` and `tests/test_main_startup.py` (new handler registration, voice and photo no longer unsupported), `tests/test_config_logging.py` (new settings).

**Manual verification** (added to the README checklist, because they need real services):

1. Send one real Telegram voice note and confirm a `kind: voice` note appears. If every default model rejects it, apply the Gemini adapter described in the format verification table.
2. Send a screenshot with a vision model configured, and a JavaScript-only link.
3. Create a routine for two minutes ahead with `/routine baru`, restart the container before it fires, and confirm it fires once.
4. Run `docker stats --no-stream` while two 5-minute voice notes are captured at the same time and confirm usage stays below 150 MiB.
5. Leave a conversation idle for 15 minutes and confirm one silent line appears and the buttons disappear.

## Requirements Coverage

| Requirement | Design components | Verified by |
|---|---|---|
| 1 Capture contract | `notes.py`, `writer.py`, `CaptureService`, `captured_messages` v3 | P12, P13, P14; examples |
| 2 Plain text | `CaptureService.save_text`, `dispatch` | P12, P13; examples |
| 3 Voice | `OpenRouterTranscriber`, `Router.transcribe`, `accept_cleanup`, pre-checks | P10, P11, P14, P15; examples |
| 4 Links | `cleaning.py`, `links.py` (`UrlGuard`, `LinkReader`, `parse_html`) | P6, P7, P8, P9, P10; examples |
| 5 Photos | `OpenRouterVisionReader`, `pick_photo_size`, `parse_vision_output` | P10, P15, P16; examples |
| 6 Feedback | `fit_confirmation`, progress edit, `delete_callback` | P10, P17; examples |
| 7 Failure and retry | `capture_retry`, `retry.py`, fixed texts, timeouts | P18, P40; examples |
| 8 Resources | `CaptureQueue`, multipart upload, no new dependency | P16; tracemalloc test; manual check |
| 9 Routine model | `model.py`, `repo.py`, `routine` table | P19, P20, P21 |
| 10 Natural-language creation | `parser.py` | P23, P24 |
| 11 Drafts | `routine_draft`, `ui.py`, `handlers.py` | P32, P34 |
| 12 Formatting | `schedule.py` | P22, P26 |
| 13 Listing | `ui.py`, housekeeping | P17, P34, P40 |
| 14 Pause and resume | `repo.py`, `engine.py` | P28, P29 |
| 15 Run now | `runner.py` manual path | P29; examples |
| 16 Editing | `routine_prompt`, `handlers.py` | P33; examples |
| 17 Deleting | `handlers.py`, `ON DELETE CASCADE` | P31; examples |
| 18 Callbacks | `ui.py` builders | P35; examples |
| 19 Scheduling and migration | `engine.py`, `runner.py`, `seed.py`, `scheduler.py` | P25, P27, P28, P30, P31; examples |
| 20 Routing | `routing.py`, `dispatch.py` | P1, P2, P3 |
| 21 `/ask` start | `ask.py` changes | P10, P36; examples |
| 22 Plain follow-up | `followup.py` | P2, P36; examples |
| 23 Reopen | `followup.py` reopen, `ask_answer_message.bank_id` | P3, P36 |
| 24 Buttons | `session_ui.py`, `ask.py` | P13, P35, P38; examples |
| 25 Ending | `selesai_command`, `expire_ask_session`, tick sweep | P37, P40; examples |
| 26 `/catat` | `catat_command` | P13, P14, P39 |
| 27 Compatibility | `routing.py` precedence | P3; examples |
| 28 Idle timeout | `config.py`, `session_is_active` | P4, P5 |
| 29 Docs and tests | README, `.env.example`, `texts.py`, superseded tests | examples; review |
| 30 Security and privacy | gate, `UrlGuard`, escaping, log rules | P7, P8, P12, P17, P18 |
| 31 Configuration | `config.py`, this document | P5; examples |
| 32 Migration | `Store._migrate` | P42; examples |
| 33 Testability | interfaces, fakes, this strategy | the whole suite |
| 34 Mobile output | `fit_confirmation`, `ui.py`, `split_telegram_html` | P10, P34, P41 |

## Sources

Official documentation was read for: [Telegram Bot API](https://core.telegram.org/bots/api), [Bots FAQ](https://core.telegram.org/bots/faq), [Bot features](https://core.telegram.org/bots/features), [Bot guidelines](https://core.telegram.org/bots/guidelines), [OpenRouter speech-to-text](https://openrouter.ai/docs/guides/overview/multimodal/stt), [OpenRouter audio](https://openrouter.ai/docs/guides/overview/multimodal/audio), [OpenRouter image inputs](https://openrouter.ai/docs/guides/overview/multimodal/image-understanding), [Whisper Large V3 Turbo on OpenRouter](https://openrouter.ai/openai/whisper-large-v3-turbo), [OpenAI transcription](https://developers.openai.com/api/docs/guides/speech-to-text), [Gemini audio](https://ai.google.dev/gemini-api/docs/audio), [python-telegram-bot JobQueue](https://docs.python-telegram-bot.org/en/stable/telegram.ext.jobqueue.html) and [ConversationHandler](https://docs.python-telegram-bot.org/en/stable/telegram.ext.conversationhandler.html), [APScheduler 3.x user guide](https://apscheduler.readthedocs.io/en/3.x/userguide.html), [Kubernetes CronJob](https://kubernetes.io/docs/concepts/workloads/controllers/cron-jobs/), [PEP 495](https://peps.python.org/pep-0495/), [zoneinfo](https://docs.python.org/3/library/zoneinfo.html), [OWASP SSRF Prevention](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html), [httpx extensions](https://www.python-httpx.org/advanced/extensions/) and [SQLite ALTER TABLE](https://sqlite.org/lang_altertable.html). Field reports used as secondary evidence: [openai-node #109](https://github.com/openai/openai-node/issues/109) and [Hermes agent #68719](https://github.com/NousResearch/hermes-agent/issues/68719).

Content was rephrased for compliance with licensing restrictions.
