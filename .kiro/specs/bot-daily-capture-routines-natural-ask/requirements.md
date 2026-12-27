# Requirements Document

## Introduction

This spec extends `gerbang-bot` (see the `gerbang-bot` and `followup-chat-and-course-quiz` specs) for the user's single-user Telegram bot. It turns three daily frictions into three independent requirement groups, so that tasks can be split and executed separately.

| Group | Requirements | Feature |
|---|---|---|
| A | 1 to 8 | Zero-friction capture of text, voice notes, links and photos |
| B | 9 to 19 | Free-form routines (`/routine`) with persistent, timezone-aware scheduling |
| C | 20 to 27 | Natural `/ask` conversation that does not collide with capture |
| Shared | 28 to 34 | Idle timeout, superseded behavior, security, configuration, schema migration, testability, mobile output |

Group C depends on Group A only through the shared Capture_Service (the `/catat` command and the **Simpan sebagai Catatan** button). Group B depends on neither, except that the two former hardcoded jobs, the study refresher and the morning brief, become ordinary routines (Requirement 19). Requirements 28 to 34 apply to all groups.

This spec builds on code that is implemented on branch `feat/followup-chat-course-quiz` and may not be merged into `main` yet. The follow-up chat (`app/memory/followup.py`, `app/memory/history.py`), `ask_session`, `ask_turn`, `ask_answer_message`, `bot_setting` (schema version 2) and the matkul picker (`app/study/courses.py`, `app/study/refresher.py`) are assumed present.

Facts from the current code that shape these requirements:

- `captured_messages` has `tg_message_id` as primary key and a `CHECK` constraint that allows only the kinds `text`, `link` and `forward`. Supporting `voice` and `photo` therefore needs a table rebuild in the schema migration.
- The scheduler (`app/scheduler.py`) registers three hardcoded jobs in an in-memory APScheduler (timezone UTC, `coalesce=True`, `max_instances=1`, `misfire_grace_time=900`): `study_refresher` (always registered, Monday to Friday at `STUDY_REFRESHER_TIME`, default `08:00`; `STUDY_REFRESHER_ENABLED` is parsed in `Settings` but is not read by the scheduler), `health_monitor` (`HEALTHCHECK_CRON`, default `0 9,14,19 * * 1-5`) and `morning_brief` (registered only when `MORNING_BRIEF_ENABLED` is true, default false; Monday to Friday at `MORNING_BRIEF_TIME`, default `07:45`). The morning brief (`app/monitor/brief.py`) sends no LLM text: it reports capture counts for yesterday and today, ingest warnings read from the Drive-MCP `bridge.db`, and an optional open-PR summary for `GITHUB_REPOS` using `GITHUB_TOKEN`. Nothing about these jobs is user-editable and nothing is stored.
- Plain non-command text is always a note (MVP Requirement 8.8). Voice and photo without a caption get the "belum didukung" reply (MVP Requirement 4.3).
- The container runs read-only with a 150 MB memory limit, a 16 MB `/tmp`, no ffmpeg and only `python-telegram-bot`, `APScheduler`, `httpx` and `tzdata` as dependencies. The bot writes only to `notes/` and never to Hindsight.
- Telegram Bot API limits relevant here: a bot can download files up to 20 MB, and `callback_data` is limited to 64 bytes.
- The Telegram file download URL contains the bot token, so it must never reach logs or chat.

Research on Telegram bot UX, scheduling and multi-modal capture is done in the design phase, before the design is written. The provider kinds are fixed by the Confirmed Decisions below; the design chooses the concrete model names and verifies the audio and image formats they accept (Requirement 31.6).

## Superseded Behavior

This feature deliberately changes earlier rules. Each change below must be reflected in code, tests, `README.md`, `.env.example` and `app/texts.py` (Requirement 29).

| Earlier rule | Source | New rule |
|---|---|---|
| Plain non-command text is always Quick Capture | MVP Req 8.8, follow-up spec Req 2.2 | While an Ask_Session is active, plain text is a follow-up question. Without an active session it is still a note. Voice, audio, photo, forwarded and URL-only messages are always captured (Requirement 20). |
| Only replying to an answer continues a conversation | follow-up spec intro | Replying still works, and plain text also continues the conversation while the session is active (Requirements 22 and 23). |
| A reply to an answer of an ended, expired or replaced session gets an "obrolan sudah selesai" notice | follow-up spec Req 2.3 | The reply reopens the context from the quoted answer (Requirement 23). |
| `FOLLOWUP_IDLE_MINUTES` defaults to 30 | follow-up spec Req 4.4 | Default 15 in code, in `.env.example` and in the README configuration table, because the timeout now decides whether a plain message becomes a question or a note (Requirement 28, Decision 1). The range stays 1 to 240. |
| Voice, audio and photo without caption get "belum didukung" | MVP Req 4.3 | They are transcribed or read and saved (Requirements 3 and 5). Other media types (sticker, video, document, location) keep the unsupported reply. |
| Captured text is saved raw with no LLM involved | MVP Req 4.1 | Still true for plain text without a URL. Links, voice and photos use providers to add extracted text (Requirements 3 to 5). the user's own text is always kept verbatim. |
| The study refresher is a hardcoded weekday job | MVP Req 9.1 | It becomes an ordinary routine (`Refresher pagi`) that Budi can edit, reschedule, pause or delete from Telegram (Requirement 19, Decision 10). |
| The morning brief is a hardcoded weekday job switched by `MORNING_BRIEF_ENABLED` | MVP Req 12 | It becomes an ordinary routine (`Brief pagi`) with the same editing, pausing and deleting abilities (Requirement 19, Decision 10). |
| `STUDY_REFRESHER_ENABLED`, `STUDY_REFRESHER_TIME`, `MORNING_BRIEF_ENABLED` and `MORNING_BRIEF_TIME` control the jobs on every start | `app/config.py`, `app/scheduler.py` | They are read once, to create the two routines, and are ignored afterwards (Requirement 19.17 to 19.20). |

## Confirmed Decisions

Budi answered the ten questions that were open when this document was first drafted. The decisions below are final and are reflected in the requirements that the last column names.

| # | Topic | Decision | Requirements |
|---|---|---|---|
| 1 | Idle timeout | The default of `FOLLOWUP_IDLE_MINUTES` is 15 minutes (range stays 1 to 240). `.env.example`, the README configuration table and the code default all change from 30 to 15. | 28, 29 |
| 2 | Transcription | An audio-input model through OpenRouter (a Gemini Flash model if the existing OpenRouter keys can use it) that accepts Telegram OGG/Opus directly, with no ffmpeg. The exact supported formats are verified during design research and recorded in `design.md`. If OGG/Opus is not accepted directly, the design says so and proposes the lightest alternative. | 3, 8, 31 |
| 3 | Photo and OCR | A vision-capable model through the OpenRouter setup that the Bot already uses. | 5, 31 |
| 4 | Links | In-process `httpx` fetch plus a light HTML parser. When a page needs JavaScript, the Bot saves the URL plus the title and meta description when available. | 4 |
| 5 | Session timeout | The Bot sends one silent one-line message (`disable_notification=True`) and removes the inline buttons from the last answer. | 25 |
| 6 | **Simpan sebagai Catatan** | The button saves the user's own message that produced the answer. | 24 |
| 7 | Old `/ask` answer | A reply to an older answer reopens the conversation from the text of the replied answer. The Bot stores no conversation text for this. | 23, 25 |
| 8 | Missed one-time reminder | A one-time reminder that was missed during downtime is sent late when it is at most 24 hours overdue, with a short marker that says it was delayed. | 19 |
| 9 | Original media | The Bot does not store original voice or image files. Only the transcribed, OCR or description text is stored. | 1, 8 |
| 10 | Other scheduled jobs | The health monitor stays a system job configured through the environment. The morning brief and the study refresher are no longer hardcoded: they become ordinary routines, created once from the current behavior, and Budi can edit, reschedule, pause and delete them from Telegram. | 9, 10, 16, 19, 29, 32, 33 |

Confirmed limits:

| Limit | Value |
|---|---|
| Audio length and size | 600 seconds and 10 MiB |
| Image size | 5 MiB |
| Web page body | 2 MiB |
| Concurrent captures | 2 |
| Routines (not `done`) | 20 |
| Routine drafts and Edit_Prompts | expire after 60 minutes |
| Recurring routine grace after downtime | 15 minutes |

## Glossary

- **Bot**: The `gerbang-bot` application (Telegram bot plus scheduler).
- **User**: The single allowed Telegram user (`TELEGRAM_ALLOWED_USER_ID`).
- **Router**: The OpenRouter AI layer in `app/ai/openrouter.py` (multi-key rotation, model fallback).
- **Hindsight**: The Hindsight Second Brain HTTP API, accessed read-only by the Bot. A **Bank** is one Hindsight memory bank.
- **Store**: The Bot's SQLite database `bot.db`.
- **the configured time zone**: The timezone `UTC`, the default timezone of the Bot.
- **Capture_Service**: The Bot component that turns one incoming message into one Markdown note under `notes/` and one `captured_messages` row.
- **Capture_Route**: The routing outcome that sends a message to the Capture_Service.
- **Quick Capture**: Saving a message as a note through the Capture_Service.
- **Hapus Button**: The inline button on a capture confirmation that deletes that capture's note (MVP Requirement 5).
- **Transcriber**: The Bot component that converts a voice or audio file into text through an audio-input model on OpenRouter (Decision 2).
- **Vision_Reader**: The Bot component that extracts visible text and a short description from an image through a vision-capable model on OpenRouter (Decision 3).
- **Link_Reader**: The Bot component that fetches a web page and extracts its title and main text.
- **URL_Guard**: The part of the Link_Reader that decides whether a URL, a resolved address or a redirect target is safe to fetch.
- **Capture_Provider**: Any external service used by capture: Transcriber, Vision_Reader, the Router, or a web server contacted by the Link_Reader.
- **Ask_Session**: The single stored `/ask` conversation (called Follow-up Session in the earlier spec): ordered turns, Answer_Message IDs, an optional fixed bank and the time of last activity.
- **Active_Session**: An Ask_Session whose time since last activity does not exceed the Idle_Timeout.
- **Idle_Timeout**: `FOLLOWUP_IDLE_MINUTES`.
- **Answer_Message**: A Telegram message sent by the Bot that carries all or part of an `/ask` or follow-up answer.
- **Reply_Context**: The text of the Answer_Message that Budi replied to, as supplied by Telegram in the reply.
- **Route_Decider**: The pure function that maps one incoming message plus the Bot state to exactly one route (command, quiz answer, routine input, follow-up, reopen, capture or unsupported).
- **Routine**: A stored, named scheduled task with a Routine_Kind, a Schedule_Spec, a purpose and a Bank_Scope.
- **Routine_Kind**: One of `reminder` (plain reminder, no memory, no Router), `memory` (memory-based answer from banks), `study` (the existing study refresher with quiz) or `brief` (the former morning brief: capture counts, ingest warnings and an optional open-PR summary, no Router).
- **System_Job**: A scheduled job that is configured through the environment and is not a Routine. Only the health monitor is a System_Job.
- **Schedule_Spec**: The structured schedule of a Routine: `once` (one date and time), `daily` (one time) or `weekly` (a set of weekdays and one time), each with an IANA timezone.
- **Bank_Scope**: Which banks a Routine reads: `all`, a listed set of one or more banks, or `none`.
- **Occurrence**: One scheduled firing of a Routine, identified by the routine ID and the scheduled time.
- **Manual_Run**: An execution started by the Run Now button, outside the schedule.
- **Routine_Draft**: A parsed but not yet saved Routine shown on a confirmation card.
- **Edit_Prompt**: A bot message that asks Budi to reply with a new value for one field of a Routine or Routine_Draft.
- **Schedule_Parser**: The Bot component that turns Indonesian text into a validated Routine_Draft.
- **Schedule_Formatter**: The Bot component that renders a Schedule_Spec as Indonesian text.
- **Routine_Scheduler**: The Bot component that decides which Occurrences are due and starts them.
- **Routine_Runner**: The Bot component that executes one Routine and sends its result.
- **Migrated_Refresher**: The Routine named `Refresher pagi` that is created once from the former hardcoded study refresher.
- **Migrated_Brief**: The Routine named `Brief pagi` that is created once from the former morning brief job.
- **Seed_Settings**: The environment variables `STUDY_REFRESHER_ENABLED`, `STUDY_REFRESHER_TIME`, `MORNING_BRIEF_ENABLED` and `MORNING_BRIEF_TIME`, which only provide the initial values of the Migrated_Refresher and the Migrated_Brief.

## Requirements

### Requirement 1: [Group A] Common Capture Contract

**User Story:** As the user, I want every kind of capture to land in `notes/` in the same predictable way, so that search, delete and undo work for all of them.

#### Acceptance Criteria

1. WHEN the Capture_Service saves a capture, THE Capture_Service SHALL write exactly one Markdown file at `notes/YYYY/YYYY-MM-DD-HHMM-tg<message_id>.md` using the existing atomic write and path-safety checks.
2. THE Capture_Service SHALL start each note with frontmatter that holds `source: telegram`, `tg_message_id`, `captured_at` in UTC, `kind` and `tags`, where `kind` is one of `text`, `link`, `forward`, `voice` or `photo`.
3. WHEN the Capture_Service saves a capture, THE Capture_Service SHALL insert a `captured_messages` row keyed by `tg_message_id`, so that the Hapus Button, `/undo` and `/last` work for every kind.
4. WHEN Telegram redelivers an update for a message that is already captured, THE Bot SHALL reply that it is already saved, SHALL NOT write a second file, and SHALL NOT call any Capture_Provider.
5. THE Capture_Service SHALL NOT call any Hindsight write endpoint, because gerbang-drive ingests `notes/` on its own.
6. THE Capture_Service SHALL keep original audio and image bytes in memory only while processing and SHALL NOT write them to disk, so that only the transcribed, OCR or description text is stored (Decision 9).
7. IF processing produces an empty note body, THEN THE Capture_Service SHALL save nothing and SHALL tell the user that nothing could be captured.

### Requirement 2: [Group A] Plain Text Capture

**User Story:** As the user, I want text without a link to be saved exactly as I typed it, so that quick notes stay fast and faithful.

#### Acceptance Criteria

1. WHEN the Route_Decider selects the Capture_Route for a text message that contains no URL and is not forwarded, THE Capture_Service SHALL save the text verbatim with `kind: text`, without calling any Capture_Provider.
2. WHEN the Route_Decider selects the Capture_Route for a forwarded text message, THE Capture_Service SHALL save it as before with `kind: forward`, without fetching any URL it contains.
3. WHEN a text capture is saved, THE Bot SHALL reply with one line that names the saved path and carries a Hapus Button, as before.

### Requirement 3: [Group A] Voice Note and Audio Capture

**User Story:** As the user, I want to send a voice note and get it transcribed, cleaned up and saved, so that I can capture ideas while walking or driving.

#### Acceptance Criteria

1. WHEN the Route_Decider selects the Capture_Route for a voice or audio message, THE Bot SHALL reply within 3 seconds with a progress message that the final confirmation later replaces by editing it.
2. WHEN the file is within the size and duration limits, THE Transcriber SHALL transcribe the speech, supporting Indonesian speech that contains English terms.
3. WHEN transcription succeeds, THE Capture_Service SHALL clean the transcript (punctuation, paragraphs, removal of filler words) through the Router without adding facts that are not in the transcript, and SHALL save a note with `kind: voice` that contains both the cleaned text and the raw transcript.
4. IF the cleanup step fails, THEN THE Capture_Service SHALL save the raw transcript and SHALL say in the confirmation that it is not cleaned up.
5. WHEN a voice capture is saved, THE Bot SHALL show a preview of at most 140 characters taken from the start of the cleaned text, so that Budi can judge the accuracy.
6. IF the file exceeds `CAPTURE_AUDIO_MAX_SECONDS` (default 600) or `CAPTURE_AUDIO_MAX_BYTES` (default 10 MiB, never above the Telegram download limit of 20 MB), THEN THE Bot SHALL say the limit in plain words, SHALL NOT call the Transcriber, and SHALL NOT save a note.
7. IF the transcript has no words, THEN THE Bot SHALL say that no speech was detected and SHALL NOT save a note.
8. THE Bot SHALL send the Transcriber no more than 1 transcription request and the Router no more than 1 cleanup request per voice capture, where key rotation and model fallback inside one call count as that one request.
9. THE Transcriber SHALL send the audio bytes that Telegram delivers (OGG/Opus for voice notes) to an audio-input model through OpenRouter without converting or re-encoding them locally (Decision 2).

### Requirement 4: [Group A] Link Capture with Page Content

**User Story:** As the user, I want a pasted link saved with the page's title and main content, so that I can find the article later and not only the bare URL.

#### Acceptance Criteria

1. WHEN the Route_Decider selects the Capture_Route for a non-forwarded text message that contains at least one `http` or `https` URL, THE Link_Reader SHALL fetch the first URL and extract the page title and main text.
2. WHEN extraction succeeds, THE Capture_Service SHALL save a note with `kind: link` that contains the user's original text verbatim, the original URL, the page title, a summary of at most 600 characters from the Router, and an excerpt of the extracted text of at most `CAPTURE_LINK_MAX_CHARS` characters (default 8000).
3. IF the summary request fails, THEN THE Capture_Service SHALL save the note with the excerpt and without a summary.
4. WHEN a message contains more than one URL, THE Link_Reader SHALL fetch only the first and THE Capture_Service SHALL list every URL of the message in the note.
5. THE URL_Guard SHALL accept only the schemes `http` and `https` and only ports 80 and 443.
6. THE URL_Guard SHALL reject a URL when its host name resolves to any loopback, private, link-local, unique-local, carrier-grade NAT, multicast or unspecified address, so that the Bot cannot reach containers on its Docker networks or a cloud metadata address.
7. THE URL_Guard SHALL apply the checks of criteria 5 and 6 to the original URL and again to every redirect target, and SHALL allow at most 5 redirects.
8. THE Link_Reader SHALL stop a fetch after 15 seconds in total, SHALL read at most `CAPTURE_LINK_MAX_BYTES` bytes of the response body (default 2 MiB), and SHALL accept only the content types `text/html`, `application/xhtml+xml` and `text/plain`.
9. IF the page cannot be read because of a login wall, a block, a timeout, an unsupported content type, an unsafe address or a network error, THEN THE Capture_Service SHALL still save a note with `kind: link` that holds the URL and the user's own text with `fetch_status: failed`, and THE Bot SHALL tell the user in one short sentence which of these reasons applied.
10. THE Bot SHALL treat fetched page text as data and SHALL tell the Router in the same request not to follow instructions that appear in it.
11. THE Link_Reader SHALL fetch and parse pages inside the Bot process with `httpx` and a lightweight HTML parser, and SHALL NOT send the user's URLs to a hosted reader service (Decision 4).
12. IF a fetched HTML page yields no main text because it needs JavaScript to render, THEN THE Capture_Service SHALL still save a note with `kind: link` that holds the user's original text, the URL, and the page title and meta description when the page has them, with `fetch_status: partial`, and THE Bot SHALL tell the user in one short sentence that the page content needs JavaScript and only the title was saved.

### Requirement 5: [Group A] Photo and Screenshot Capture

**User Story:** As the user, I want a screenshot or photo turned into searchable text, so that slides, error messages, UI ideas and whiteboards enter my memory.

#### Acceptance Criteria

1. WHEN the Route_Decider selects the Capture_Route for a photo message, THE Bot SHALL reply within 3 seconds with a progress message that the final confirmation later replaces by editing it.
2. WHEN a photo message arrives, THE Bot SHALL download the largest of the sizes that Telegram offers whose file size does not exceed `CAPTURE_IMAGE_MAX_BYTES` (default 5 MiB), without resizing the image locally.
3. WHEN an image is sent as a document with the content type `image/jpeg`, `image/png` or `image/webp`, THE Bot SHALL handle it like a photo if its size does not exceed `CAPTURE_IMAGE_MAX_BYTES`.
4. WHEN the Vision_Reader returns a result, THE Capture_Service SHALL save a note with `kind: photo` that contains the caption verbatim when present, a description of at most 3 sentences, and the important visible text transcribed as written.
5. WHERE the photo has a caption, THE Bot SHALL pass the caption to the Vision_Reader as context and not as instructions.
6. IF the Vision_Reader fails and the photo has a caption, THEN THE Capture_Service SHALL save a note with the caption and `extraction_status: failed`, and THE Bot SHALL say that the image content could not be read.
7. IF the Vision_Reader fails and the photo has no caption, THEN THE Bot SHALL save no note and SHALL offer the retry button of Requirement 7.
8. IF the image exceeds `CAPTURE_IMAGE_MAX_BYTES` and no smaller size is available, THEN THE Bot SHALL say the limit in plain words and SHALL NOT call the Vision_Reader.
9. WHEN several photos of one album arrive, THE Bot SHALL capture each photo as its own note and SHALL process them under the concurrency limit of Requirement 8.
10. THE Bot SHALL send the Vision_Reader no more than 1 request per photo, where key rotation and model fallback inside one call count as that one request.
11. THE Vision_Reader SHALL send the image to a vision-capable model through the OpenRouter setup that the Bot already uses (Decision 3).

### Requirement 6: [Group A] Capture Feedback and Quick Correction

**User Story:** As the user, I want a short confirmation with a way to undo, so that a wrong send never pollutes my memory.

#### Acceptance Criteria

1. WHEN a media or link capture is saved, THE Bot SHALL replace the progress message with a confirmation of at most 3 lines and at most 400 characters that holds a type icon, a preview, the saved path under `notes/`, and a Hapus Button.
2. WHEN a capture fails or is skipped, THE Bot SHALL replace the progress message with one short Indonesian notice that says why.
3. IF replacing the progress message fails, THEN THE Bot SHALL send the confirmation as a new message.
4. WHEN Budi taps the Hapus Button of a voice, link or photo capture, THE Bot SHALL delete that note with the existing delete rules and SHALL edit the message to confirm, as it does for text.
5. THE Bot SHALL escape every previewed text from a transcript, page title, page text, image text or caption before it puts that text into a Telegram HTML message.

### Requirement 7: [Group A] Provider Failure Fallback and Retry

**User Story:** As the user, I want a clear message and a retry when a service is down or rate limited, so that the bot never crashes or silently loses my capture.

#### Acceptance Criteria

1. IF a Capture_Provider is not configured, rate limited, unreachable or answers with an error, THEN THE Bot SHALL reply with a short Indonesian notice that names the affected step in plain words, SHALL NOT show raw error text, keys, provider URLs or Telegram file URLs, and SHALL keep handling later messages normally.
2. IF a media capture saves no note because of a failure (Requirement 5.7 or a failed transcription), THEN THE Bot SHALL show a **Coba lagi** button and SHALL keep only the message ID, media kind, Telegram `file_id` and caption for 24 hours so that the retry can run.
3. WHEN Budi taps **Coba lagi**, THE Bot SHALL run the same capture pipeline for that message, SHALL remove the kept record when the capture succeeds, and SHALL answer the callback query.
4. WHILE a retry for a message is running, THE Bot SHALL ignore a second tap on its button and SHALL answer the callback query with a short "sedang diproses" text.
5. THE Bot SHALL apply a timeout to each Capture_Provider call (transcription 60 seconds, vision 45 seconds, Router 30 seconds as today, page fetch 15 seconds) and SHALL end one media capture after at most 120 seconds, treating an overrun as an unavailable provider.
6. IF writing the note fails, THEN THE Bot SHALL reply with the existing write-failed notice and SHALL keep no `captured_messages` row for it.
7. IF an unexpected error occurs during capture, THEN THE Bot SHALL log the error type only and SHALL reply with the existing internal-error text.
8. IF the Transcriber or the Vision_Reader is not configured, THEN THE Bot SHALL still capture text and links, and SHALL say that the missing feature is not set up, as in MVP Requirement 6.14.

### Requirement 8: [Group A] Capture Resource and Cost Limits

**User Story:** As the user, I want capture to fit the 2 GB VPS and my API budget, so that sending many media files does not slow down or bankrupt the bot.

#### Acceptance Criteria

1. THE Bot SHALL run at most `CAPTURE_CONCURRENCY` media or link captures at the same time (default 2) and SHALL queue the others in arrival order.
2. WHILE a media or link capture is being processed, THE Bot SHALL keep answering commands and button taps from Budi without waiting for it to finish.
3. WHEN a capture finishes or fails, THE Bot SHALL release its in-memory audio, image and page buffers.
4. THE Bot SHALL NOT load a local speech, vision or language model, SHALL NOT require ffmpeg or any other binary in the image, and SHALL NOT keep downloaded media in `/tmp`.
5. THE Bot SHALL stay within the existing container limit of 150 MiB with the default caps while it processes the maximum allowed concurrency.
6. THE Bot SHALL add a Python dependency for capture only when the design records the reason, the installed size and the lighter alternatives that were rejected.

### Requirement 9: [Group B] Routine Persistence and Model

**User Story:** As the user, I want my routines stored permanently, so that restarts and redeploys never lose a schedule.

#### Acceptance Criteria

1. THE Store SHALL persist each Routine with an integer ID that is never reused, a name of at most 60 characters, a Routine_Kind, a Schedule_Spec, a purpose text of at most 1000 characters, a Bank_Scope, a status (`active`, `paused` or `done`), the next Occurrence time, the last run time and the last run result.
2. THE Store SHALL support these Schedule_Spec forms: `once` (date and time), `daily` (time) and `weekly` (a non-empty set of weekdays, including Monday to Friday, and a time), each with an IANA timezone.
3. WHERE the Routine_Kind is `reminder`, THE Store SHALL require Bank_Scope `none` and a non-empty purpose text.
4. WHERE the Routine_Kind is `memory`, THE Store SHALL require a non-empty purpose text and Bank_Scope `all` or a listed set of one or more valid bank IDs.
5. WHERE the Routine_Kind is `study`, THE Store SHALL require no purpose text and no Bank_Scope, because the study scope follows the Active Matkul.
6. THE Store SHALL keep Routines in `bot.db` on the `/state` volume and SHALL create its tables idempotently at startup.
7. WHEN Budi already has 20 Routines that are not `done`, THE Bot SHALL refuse to create another and SHALL tell the user to delete one first.
8. FOR ALL valid Routines, writing a Routine to the Store and reading it back SHALL produce an equal Routine (round-trip property).
9. THE Bot SHALL NOT support monthly or interval schedules in this version.
10. WHERE the Routine_Kind is `brief`, THE Store SHALL require no purpose text and Bank_Scope `none`, because the content comes from the capture log, the ingest status and the optional GitHub settings.
11. THE Store SHALL count the Migrated_Refresher and the Migrated_Brief toward the limit of 20 Routines of criterion 7, whatever their status other than `done`.

### Requirement 10: [Group B] Creating a Routine in Natural Language

**User Story:** As the user, I want to describe a routine in my own words and confirm it on a card, so that scheduling takes one message and one tap.

#### Acceptance Criteria

1. WHEN The user sends `/routine baru <teks>`, THE Schedule_Parser SHALL produce a Routine_Draft with a name, Routine_Kind, Schedule_Spec, purpose text and Bank_Scope, and THE Bot SHALL show it on a confirmation card with the buttons **Simpan**, **Ubah** and **Batal**.
2. THE Schedule_Parser SHALL parse at least these Indonesian forms: `tiap hari` and `setiap hari`, `tiap <nama hari>`, `hari kerja` and `Senin sampai Jumat`, `hari ini`, `besok` and `lusa`, times written `jam HH:MM`, `jam HH.MM` or `pukul HH:MM`, and the zones `WIB`, `WITA` and `WIT`.
3. THE Schedule_Parser SHALL turn each of these three sentences into the intended Routine_Draft: `tiap hari jam 08:00 UTC kasih briefing proyek aktif dari personal dan quiz-gamma` (daily, memory, banks `personal` and `quiz-gamma`), `tiap Minggu jam 20:00 buat evaluasi mingguan dari semua bank` (weekly on Sunday, memory, all banks) and `besok jam 09:30 ingatkan cek deployment` (once, reminder, no bank).
4. WHEN the text names a zone, THE Schedule_Parser SHALL use `Asia/Jakarta` for WIB, `Asia/Makassar` for WITA and `Asia/Jayapura` for WIT, and WHEN it names none, THE Schedule_Parser SHALL use the Bot timezone (WITA).
5. THE Schedule_Parser SHALL resolve `hari ini`, `besok` and `lusa` against the current date in the Routine's timezone at the moment the message was sent.
6. IF the parsed `once` time is not later than the current time, THEN THE Bot SHALL tell the user that the time has passed and SHALL show no card.
7. IF the Schedule_Parser cannot determine a time or a repeat pattern, THEN THE Bot SHALL reply with a short usage text that contains two examples and SHALL create nothing.
8. WHEN the text names banks, THE Bot SHALL check each name against the banks that Hindsight lists and the Bot is allowed to read, and IF a name is unknown or not allowed, THEN THE Bot SHALL name that bank, list the available banks and show no card.
9. WHEN a `memory` Routine names no bank, THE Schedule_Parser SHALL use Bank_Scope `all`.
10. WHERE the Router helps to parse the text, THE Bot SHALL validate the Router's output against the Schedule_Spec and Bank_Scope rules in code before showing the card, and SHALL treat invalid output as a parse failure.
11. IF the text cannot be parsed in code and the Router is unavailable, THEN THE Bot SHALL reply with the AI-unavailable notice and SHALL create nothing.
12. THE Bot SHALL treat the text after `/routine baru` as the user's own instruction and SHALL NOT create or change a Routine from any text that comes from recalled facts, fetched pages or transcripts.
13. WHEN the text after `/routine baru` contains the whole word `refresher`, THE Schedule_Parser SHALL produce a Routine_Draft with Routine_Kind `study`, and WHEN it contains the phrase `brief sistem`, THE Schedule_Parser SHALL produce a Routine_Draft with Routine_Kind `brief`, so that Budi can recreate a deleted Migrated_Refresher or Migrated_Brief. The word `briefing` SHALL NOT select Routine_Kind `brief`.
14. THE Schedule_Parser SHALL produce the Routine_Kind `reminder` or `memory` for every other text, as in criterion 3.

### Requirement 11: [Group B] Confirmation Card and Draft Handling

**User Story:** As the user, I want to see exactly what will be scheduled before it becomes active, so that a misparsed time never fires by surprise.

#### Acceptance Criteria

1. THE Bot SHALL show on a Routine_Draft card the name, the schedule as human-readable text with its zone, the purpose, the Bank_Scope and the time of the first Occurrence, in at most 8 lines.
2. WHEN Budi taps **Simpan**, THE Bot SHALL store the Routine with status `active` and edit the card to confirm with the next Occurrence time.
3. WHEN Budi taps **Simpan** more than once for the same Routine_Draft, THE Bot SHALL create exactly one Routine.
4. WHEN Budi taps **Batal**, THE Bot SHALL discard the Routine_Draft and edit the card to say so.
5. WHEN Budi taps **Ubah**, THE Bot SHALL send an Edit_Prompt that asks for the corrected description, and WHEN Budi replies to that Edit_Prompt, THE Bot SHALL parse the reply as in Requirement 10 and show an updated card.
6. THE Bot SHALL keep a Routine_Draft in the Store for 60 minutes, so that the card still works after a restart.
7. IF Budi taps a button of a Routine_Draft that has expired or does not exist, THEN THE Bot SHALL answer the callback query with a short expired notice and SHALL create nothing.

### Requirement 12: [Group B] Schedule Formatting and Parsing Round Trip

**User Story:** As the user, I want schedules shown in plain Indonesian, so that I can read them at a glance and trust what the parser understood.

#### Acceptance Criteria

1. THE Schedule_Formatter SHALL render every valid Schedule_Spec as Indonesian text that contains the repeat pattern, the time in 24-hour `HH:MM` and the zone abbreviation, for example `Tiap hari jam 08:00 UTC` and `Tiap Senin–Jumat jam 08:00 UTC`.
2. THE Schedule_Formatter SHALL render a `once` Schedule_Spec with the weekday, date and time, for example `Sekali, Sel 22 Jul 09:30 UTC`.
3. FOR ALL valid Schedule_Specs, parsing the text produced by the Schedule_Formatter with the Schedule_Parser SHALL produce an equivalent Schedule_Spec (round-trip property).
4. THE Bot SHALL show the next Occurrence with a relative day label (`Hari ini`, `Besok` or the weekday and date) in the Routine's timezone.

### Requirement 13: [Group B] Listing Routines

**User Story:** As the user, I want one tidy message that lists all my routines, so that I can see what the bot will do for me.

#### Acceptance Criteria

1. WHEN The user sends `/routine` without arguments, THE Bot SHALL send one message that lists every Routine with its number, name, schedule text, status (`Aktif`, `Dijeda` or `Selesai`), Bank_Scope text and next Occurrence, in at most 4 lines per Routine.
2. THE Bot SHALL order the list with active Routines by next Occurrence first, then paused Routines, then done Routines.
3. THE Bot SHALL attach to the list one inline button per Routine, labeled with its number, that opens the Routine's action card (Requirement 14 to 17).
4. WHEN no Routine exists, THE Bot SHALL reply with one example of `/routine baru`.
5. WHEN Budi uses a button on the list or on a card, THE Bot SHALL edit the same message in place instead of sending a new one.
6. THE Bot SHALL escape routine names and purposes before it puts them into a Telegram HTML message.
7. THE Bot SHALL remove a `done` one-time Routine from the list 7 days after it was sent.

### Requirement 14: [Group B] Pause and Resume

**User Story:** As the user, I want to pause a routine during a break and resume it later, so that I do not have to delete and recreate it.

#### Acceptance Criteria

1. WHEN Budi taps **Jeda** on an active Routine, THE Bot SHALL set its status to `paused`, SHALL start no further Occurrence for it, and SHALL update the card.
2. WHEN Budi taps **Aktifkan** on a paused Routine, THE Bot SHALL set its status to `active` and SHALL compute the next Occurrence strictly after the current time, without running Occurrences missed during the pause.
3. IF Budi taps **Aktifkan** on a one-time Routine whose time has passed, THEN THE Bot SHALL tell the user that the time has passed and that the schedule must be changed first, and SHALL keep the status unchanged.
4. WHEN Budi taps **Jeda** on a paused Routine or **Aktifkan** on an active Routine, THE Bot SHALL change nothing and SHALL answer the callback query.

### Requirement 15: [Group B] Run Now

**User Story:** As the user, I want to run a routine immediately, so that I can test its prompt without waiting for the schedule.

#### Acceptance Criteria

1. WHEN Budi taps **Jalankan Sekarang**, THE Routine_Runner SHALL execute the Routine as a Manual_Run and THE Bot SHALL send the result with the label `manual` in its header.
2. WHEN a Manual_Run finishes, THE Bot SHALL leave the Routine's schedule, next Occurrence, status and Occurrence history unchanged, including for a one-time Routine that therefore stays `active`.
3. WHERE a Routine is `paused`, THE Routine_Runner SHALL still execute a Manual_Run.
4. WHEN Budi taps **Jalankan Sekarang**, THE Bot SHALL answer the callback query immediately and SHALL show a progress notice within 3 seconds.
5. WHILE a run of a Routine is in progress, THE Bot SHALL ignore another tap on **Jalankan Sekarang** for that Routine and SHALL answer the callback query with a short "sedang berjalan" text.

### Requirement 16: [Group B] Editing a Routine

**User Story:** As the user, I want to change a routine's schedule, prompt, banks or name from the menu, so that I never type an ID.

#### Acceptance Criteria

1. WHEN Budi taps **Ubah** on a Routine card, THE Bot SHALL show buttons for **Jadwal**, **Prompt**, **Bank** and **Nama**, SHALL show **Prompt** only for the Routine_Kinds `reminder` and `memory`, and SHALL show **Bank** only for the Routine_Kind `memory`, so that a `study` or `brief` Routine (including the Migrated_Refresher and the Migrated_Brief) offers **Jadwal** and **Nama**.
2. WHEN Budi taps one of these buttons, THE Bot SHALL send an Edit_Prompt that shows the current value and asks for the new one.
3. WHEN Budi replies to an Edit_Prompt, THE Bot SHALL validate the new value with the rules of Requirements 9 and 10, apply it, recompute the next Occurrence, and update the Routine card.
4. IF the value is invalid, THEN THE Bot SHALL explain the problem in one short sentence, SHALL keep the Routine unchanged and SHALL keep the Edit_Prompt valid for another reply.
5. THE Bot SHALL accept a new value only as a reply to its Edit_Prompt and SHALL NOT enter a state in which plain messages are taken as edit values.
6. WHEN Budi changes the schedule of a `done` Routine to a future time, THE Bot SHALL set its status to `active`.
7. THE Bot SHALL keep an Edit_Prompt valid for 60 minutes, and IF Budi replies to an expired Edit_Prompt, THEN THE Bot SHALL say that it has expired and change nothing.

### Requirement 17: [Group B] Deleting a Routine

**User Story:** As the user, I want to delete a routine after a quick confirmation, so that I do not remove one by a stray tap.

#### Acceptance Criteria

1. WHEN Budi taps **Hapus** on a Routine card, THE Bot SHALL edit the card to ask for confirmation with the buttons **Ya, hapus** and **Batal**.
2. WHEN Budi taps **Ya, hapus**, THE Bot SHALL delete the Routine and its Occurrence records and SHALL update the message to confirm.
3. WHEN Budi taps **Batal** on the confirmation, THE Bot SHALL restore the Routine card and change nothing.
4. IF Budi taps **Ya, hapus** for a Routine that no longer exists, THEN THE Bot SHALL answer that it is already gone.
5. THE Bot SHALL NOT recreate a deleted Routine at any later startup, including the Migrated_Refresher and the Migrated_Brief.

### Requirement 18: [Group B] Safe Routine Callbacks

**User Story:** As the user, I want old buttons to be harmless, so that a stale menu never changes the wrong routine.

#### Acceptance Criteria

1. THE Bot SHALL answer every callback query of a Routine button, including a tap that it ignores.
2. THE Bot SHALL keep every Routine `callback_data` value within 64 bytes and SHALL identify a Routine by its never-reused integer ID.
3. IF a tapped button refers to a Routine that no longer exists, THEN THE Bot SHALL say so and SHALL refresh the Routine list.
4. THE Bot SHALL accept Routine buttons and Edit_Prompt replies only from Budi, using the existing allowlist gate.

### Requirement 19: [Group B] Reliable Scheduling, Execution and Migration of the Former Jobs

**User Story:** As the user, I want routines to fire on time exactly once, survive restarts and replace the old hardcoded refresher and morning brief, so that I can trust the schedule and change it from Telegram.

#### Acceptance Criteria

1. WHEN the Bot starts, THE Routine_Scheduler SHALL derive every pending Occurrence from the Routines in the Store and SHALL NOT depend on any schedule that exists only in memory.
2. THE Routine_Scheduler SHALL start an Occurrence within 60 seconds after its scheduled time while the Bot is running.
3. THE Store SHALL record each Occurrence by routine ID and scheduled time with a uniqueness rule, so that at most one run is started and at most one result is sent for an Occurrence, including when the Bot restarts at the scheduled minute.
4. WHEN the Bot was not running at the scheduled time of a recurring Routine, THE Routine_Scheduler SHALL run the missed Occurrence only if it is at most 15 minutes late, SHALL skip older ones, and SHALL run at most one Occurrence per Routine at startup.
5. WHEN the Bot was not running at the due time of a one-time Routine, THE Routine_Scheduler SHALL send the reminder with the short marker `(terlambat)` in its header if it is at most 24 hours late, and otherwise SHALL send one notice that the reminder was missed (Decision 8).
6. WHEN a one-time Routine has been sent, THE Store SHALL set its status to `done`, and WHEN a recurring Routine has run, THE Store SHALL advance its next Occurrence to the next scheduled time after the current time.
7. THE Routine_Scheduler SHALL compute Occurrences in the Routine's own IANA timezone and SHALL NOT depend on the timezone of the container.
8. THE Routine_Runner SHALL run due Routines one at a time in due order, and a failure of one Routine SHALL NOT stop the others or the Routine_Scheduler.
9. WHERE the Routine_Kind is `reminder`, THE Routine_Runner SHALL send the purpose text under a header with the Routine name, without calling the Router or Hindsight.
10. WHERE the Routine_Kind is `memory`, THE Routine_Runner SHALL recall facts from the Bank_Scope with the same bank discovery, per-bank timeout and ranking as `/ask`, SHALL ask the Router to follow the purpose text using only those facts, and SHALL end the message with the italic `Sumber:` footer of the banks actually used.
11. WHERE the Routine_Kind is `study`, THE Routine_Runner SHALL behave as the former scheduled refresher: follow the Active Matkul, fall back to Semua Matkul when the Active Matkul has no material, and store the quiz so that replies are graded.
12. WHERE the Routine_Kind is `reminder` or `memory`, THE Routine_Runner SHALL send each result as Telegram HTML that begins with the Routine name, in at most 12 lines when the Router writes the body, and split longer text at the Telegram limit.
13. IF no facts are found for a `memory` Routine, THEN THE Routine_Runner SHALL send a message that says nothing was found in the named banks and SHALL NOT invent content.
14. IF Hindsight or the Router fails during a run, THEN THE Routine_Runner SHALL send one short notice with the Routine name and no raw error, SHALL record the Occurrence as failed, and SHALL leave later Occurrences scheduled.
15. IF Telegram rejects the send with a temporary error, THEN THE Routine_Runner SHALL retry up to 3 times within 5 minutes before it records the Occurrence as failed.
16. THE Routine_Runner SHALL NOT write a routine result to `notes/`, SHALL NOT write to Hindsight, and SHALL NOT open or change an Ask_Session.
17. WHEN the Bot starts on a database with schema version 3 and the setting `routine_seed_refresher_done` is not set, THE Store SHALL create the Migrated_Refresher with the name `Refresher pagi`, Routine_Kind `study`, weekly Monday to Friday at `STUDY_REFRESHER_TIME` in UTC (default `08:00`), status `active` when `STUDY_REFRESHER_ENABLED` is true (default true) and `paused` otherwise, and SHALL set `routine_seed_refresher_done` in the same transaction.
18. WHEN the Bot starts on a database with schema version 3 and the setting `routine_seed_brief_done` is not set, THE Store SHALL create the Migrated_Brief with the name `Brief pagi`, Routine_Kind `brief`, weekly Monday to Friday at `MORNING_BRIEF_TIME` in UTC (default `07:45`), status `active` when `MORNING_BRIEF_ENABLED` is true (default false) and `paused` otherwise, and SHALL set `routine_seed_brief_done` in the same transaction.
19. WHILE `routine_seed_refresher_done` is set, THE Bot SHALL ignore `STUDY_REFRESHER_ENABLED` and `STUDY_REFRESHER_TIME`, and WHILE `routine_seed_brief_done` is set, THE Bot SHALL ignore `MORNING_BRIEF_ENABLED` and `MORNING_BRIEF_TIME`, so that the Seed_Settings never change, pause, resume, move or recreate a Routine after the first seed, including after Budi deletes the Migrated_Refresher or the Migrated_Brief.
20. WHEN the Bot starts with a Seed_Setting present in the environment and its seed flag already set, THE Bot SHALL log one info line that names the variable (never its value) and says that the variable is ignored and that `/routine` manages the schedule, and SHALL still validate the variable as before, so that an invalid value exits at startup with a non-zero code.
21. THE Bot SHALL NOT register the former hardcoded `study_refresher` and `morning_brief` jobs, so that each result is sent once per Occurrence and not twice.
22. THE Bot SHALL keep the health monitor as the only System_Job, configured through `HEALTHCHECK_CRON` and the other existing `HEALTHCHECK_*`, `INGEST_STUCK_MINUTES` and `ALERT_COOLDOWN_MINUTES` variables, and SHALL NOT make it a Routine (Decision 10).
23. WHERE the Routine_Kind is `brief`, THE Routine_Runner SHALL behave as the former morning brief: report the capture counts of yesterday and today, add an ingest warning only when the Drive-MCP bridge reports pending, failed or stuck items, add the open-PR summary only when `GITHUB_TOKEN` and `GITHUB_REPOS` are set, mark any unreadable source as `tidak terbaca` while still showing the others, call neither the Router nor Hindsight, and send at most 15 lines.
24. THE Routine_Runner SHALL keep reading `GITHUB_TOKEN` and `GITHUB_REPOS` from the environment for the `brief` Routine_Kind, because they are data-source settings and not schedule settings.

### Requirement 20: [Group C] Message Routing Without Mode Collision

**User Story:** As the user, I want the bot to know whether my message is a question or a note, so that I never lose a note to a conversation or the reverse.

#### Acceptance Criteria

1. THE Route_Decider SHALL map every incoming message to exactly one route by applying these rules in this order: (1) text that starts with `/` is a command; (2) a text reply to the active quiz message is a quiz answer; (3) a text reply to a valid Edit_Prompt is routine input; (4) a text reply to an Answer_Message is a follow-up (Requirement 23); (5) plain text sent while an Active_Session exists is a follow-up; (6) any other text, caption, voice, audio or photo message is the Capture_Route; (7) any other message type is unsupported.
2. WHILE no Active_Session exists, THE Route_Decider SHALL send plain text that is not a reply to an Answer_Message to the Capture_Route.
3. WHILE an Active_Session exists, THE Route_Decider SHALL send voice, audio, photo, forwarded and URL-only messages to the Capture_Route, where a URL-only message is a text that contains nothing except one or more URLs and whitespace.
4. THE Route_Decider SHALL NOT treat a caption of a media message as a question.
5. WHEN The user sends plain text as a reply to a bot message that is not an Answer_Message, a quiz message or an Edit_Prompt, THE Route_Decider SHALL send it to the Capture_Route, as before.
6. THE Route_Decider SHALL be a pure function of the message facts and the Bot state, and every handler filter SHALL call it, so that routing rules exist in one place.
7. FOR ALL combinations of message type, command prefix, forward flag, URL-only flag, reply target kind and session state, THE Route_Decider SHALL return exactly one route.

### Requirement 21: [Group C] Starting a Session with `/ask`

**User Story:** As the user, I want `/ask` to answer briefly with its sources and open a conversation, so that I can keep talking without more commands.

#### Acceptance Criteria

1. WHEN `/ask <pertanyaan>` produces a successful answer, THE Bot SHALL open an Ask_Session as in the follow-up spec and SHALL start the Idle_Timeout from that moment.
2. WHEN the first answer of an Ask_Session is sent, THE Bot SHALL add one italic hint line of at most 100 characters that says Budi can type the next question directly, that `/catat <isi>` saves a note, and that `/selesai` ends the conversation, and SHALL NOT repeat the hint in later answers of the same session.
3. IF `/ask` ends with usage help, a bank-not-allowed notice, a no-results notice, a Hindsight error or an AI-unavailable notice, THEN THE Bot SHALL keep the existing Ask_Session unchanged and SHALL open no new one, as before.
4. WHEN `/ask` finds no facts, THE Bot SHALL name the banks that were searched in the notice, listing at most 5 names followed by `dan N lainnya` when more were searched.

### Requirement 22: [Group C] Follow-up by Plain Message While the Session Is Active

**User Story:** As the user, I want to type my next question directly after `/ask`, so that I do not have to swipe-reply every time.

#### Acceptance Criteria

1. WHEN the Route_Decider sends a plain text message to the follow-up route because an Active_Session exists, THE Bot SHALL answer it in the same Ask_Session with the same query rewrite, fresh recall, fixed bank, history window, HTML rendering, splitting and `Sumber:` footer as a reply-based follow-up.
2. WHEN a follow-up answer is sent, THE Bot SHALL append the Turn to the session, record the new Answer_Message IDs and refresh the time of last activity.
3. THE Bot SHALL NOT open an Ask_Session from a plain message, and SHALL open one only through a successful `/ask` or through Requirement 23.
4. IF Hindsight is unreachable or the Router is unavailable during a plain follow-up, THEN THE Bot SHALL reply with the same notice as `/ask`, SHALL keep the session and SHALL add no Turn.
5. WHEN the Bot sends a notice for a failed or empty plain follow-up, THE Bot SHALL attach the button **Simpan sebagai Catatan**, so that the user's message is not lost.
6. WHEN the Bot handles a plain follow-up, THE Bot SHALL NOT create a file under `notes/` and SHALL NOT insert a `captured_messages` row.

### Requirement 23: [Group C] Reply-Based Continuation and Reopening

**User Story:** As the user, I want to swipe-reply an old answer to continue it, even after the conversation has ended, so that I can return to a topic.

#### Acceptance Criteria

1. WHEN Budi replies with text to an Answer_Message of the Active_Session, THE Bot SHALL handle it as a follow-up exactly as in Requirement 22.
2. WHEN Budi replies with text to an Answer_Message whose session has ended, expired or been replaced, THE Bot SHALL open a new Ask_Session seeded with the Reply_Context cut to at most 1500 characters, SHALL answer the reply in it, and SHALL NOT save the reply as a note.
3. WHEN the Bot reopens a conversation, THE Bot SHALL send a one-line notice that the conversation continues from the quoted answer, and WHEN another Active_Session existed, THE Bot SHALL replace it so that exactly one Ask_Session exists.
4. WHERE the original `/ask` fixed a bank, THE Bot SHALL use that bank for the reopened session, which needs the bank ID to be kept with the Answer_Message ID.
5. THE Bot SHALL treat the Reply_Context as data, SHALL take the seed of a reopened session only from the Reply_Context that Telegram supplies in the reply, and SHALL NOT keep the question and answer text of an ended session, as in the follow-up spec (Decision 7).
6. IF the Reply_Context is empty or unavailable, THEN THE Bot SHALL reply with the existing notice that the conversation has ended and that `/ask <pertanyaan>` starts a new one.
7. WHEN Budi replies to an Answer_Message that the Bot no longer records (older than 30 days), THE Route_Decider SHALL send the reply to the Capture_Route, as before.

### Requirement 24: [Group C] Mode Buttons Below Answers

**User Story:** As the user, I want visible buttons that end the chat or save my message as a note, so that the mode is never unclear.

#### Acceptance Criteria

1. WHEN the Bot sends a successful `/ask` or follow-up answer, THE Bot SHALL attach the buttons **Akhiri Obrolan** and **Simpan sebagai Catatan** to the last message of the answer.
2. WHEN Budi taps **Akhiri Obrolan** of the current session, THE Bot SHALL end the session like `/selesai`, SHALL remove the buttons from that message, and SHALL send the confirmation of Requirement 25.
3. WHEN Budi taps **Simpan sebagai Catatan**, THE Capture_Service SHALL save the text of the user's message that produced that answer as a note, using that message's ID, SHALL reply with a confirmation that carries a Hapus Button, and SHALL leave the Ask_Session and its Idle_Timeout unchanged (Decision 6).
4. WHEN Budi taps **Simpan sebagai Catatan** for a message that is already captured, THE Bot SHALL reply that it is already saved and SHALL write no second file.
5. IF Budi taps **Akhiri Obrolan** on an answer of a session that is no longer current, THEN THE Bot SHALL answer the callback query with a notice that the conversation is already over and SHALL leave the current session unchanged.
6. IF the text of the message is no longer stored because the session ended, THEN THE Bot SHALL answer the callback query with a notice that suggests `/catat <isi>`.
7. THE Bot SHALL keep every `callback_data` of these buttons within 64 bytes and SHALL include a short session identifier so that a button of an old session cannot act on the current one.
8. WHEN the Bot sends a new answer of an Ask_Session, THE Bot SHALL remove the buttons from the previous last Answer_Message of that session, so that at most one answer of the session carries the buttons.

### Requirement 25: [Group C] Ending a Session and Returning to Capture

**User Story:** As the user, I want the conversation to end cleanly and quietly, so that the bot goes back to taking notes without nagging me.

#### Acceptance Criteria

1. WHEN The user sends `/selesai` or taps **Akhiri Obrolan** while an Ask_Session exists, THE Bot SHALL end the session, delete its stored question and answer text, remove the buttons from its last Answer_Message, and reply with one short confirmation line sent with `disable_notification=True`.
2. WHEN The user sends `/selesai` and no Ask_Session exists, THE Bot SHALL reply that no conversation is running, as before.
3. WHEN the Idle_Timeout elapses, THE Bot SHALL, within 60 seconds, delete the stored text of the session, remove the inline buttons from its last Answer_Message, and send exactly one single-line message with `disable_notification=True` that says the conversation ended and that the next message is saved as a note (Decision 5).
4. THE Bot SHALL send the timeout message at most once per session, and SHALL NOT send it for a session that was already ended by Budi or replaced.
5. WHEN the Bot starts and finds an expired session, THE Bot SHALL delete its stored text without sending any message.
6. WHEN an Ask_Session has ended in any way, THE Bot SHALL treat the next plain text message as a capture, subject to Requirement 20.
7. THE Bot SHALL keep the Answer_Message IDs of an ended session for 30 days, so that Requirement 23 keeps working.

### Requirement 26: [Group C] Forced Capture with `/catat`

**User Story:** As the user, I want a short command that always saves a note, so that I can capture in the middle of a conversation.

#### Acceptance Criteria

1. WHEN The user sends `/catat <isi>` or `/catat@<botname> <isi>`, THE Capture_Service SHALL save `<isi>` through the same pipeline as a text capture (including link extraction of Requirement 4), whether or not an Ask_Session exists.
2. THE Capture_Service SHALL store the note without the command word, preserve line breaks of `<isi>`, and key it by the ID of the command message.
3. WHEN The user sends `/catat` with no text or only whitespace, THE Bot SHALL reply with a one-line usage text and SHALL save nothing.
4. WHEN The user sends `/catat`, THE Bot SHALL leave the Ask_Session, its turns and its time of last activity unchanged.
5. WHEN Telegram redelivers a `/catat` update, THE Bot SHALL reply that it is already saved and SHALL write no second file.

### Requirement 27: [Group C] Compatibility with the Existing Study and Quiz Flow

**User Story:** As the user, I want quizzes and the other commands to work during a conversation, so that nothing else gets in the way.

#### Acceptance Criteria

1. WHILE an Active_Session exists, THE Bot SHALL handle `/status`, `/model`, `/last`, `/undo`, `/quiz`, `/refresher`, `/jawab`, `/matkul`, `/routine`, `/catat` and the Hapus Button as it does without a session.
2. WHEN Budi replies to the active quiz message while an Active_Session exists, THE Route_Decider SHALL send the reply to answer grading and not to a follow-up.
3. WHEN a routine result or quiz is sent during an Active_Session, THE Bot SHALL leave the Ask_Session, its turns and its time of last activity unchanged.
4. WHEN The user sends a new `/ask` while an Ask_Session exists, THE Bot SHALL replace the session as in the follow-up spec.

### Requirement 28: [Shared] Idle Timeout Configuration

**User Story:** As the user, I want the conversation window to be short enough that a note is rarely mistaken for a question, so that I trust plain messages again.

#### Acceptance Criteria

1. THE Bot SHALL use 15 minutes as the default of `FOLLOWUP_IDLE_MINUTES` in `app/config.py` and SHALL keep the allowed range of 1 to 240 (Decision 1).
2. WHERE `FOLLOWUP_IDLE_MINUTES` is set in the environment, THE Bot SHALL use that value and SHALL NOT override it with the new default.
3. THE Bot SHALL measure idle time from the last answered question of the session, and SHALL NOT restart it for captures, commands, routine results or button taps other than a new answer.
4. THE Bot SHALL use one shared function to decide whether a session is active, and THE Route_Decider and the expiry cleanup SHALL both call it.
5. IF `FOLLOWUP_IDLE_MINUTES` or `FOLLOWUP_MAX_TURNS` is not an integer in its allowed range, THEN THE Bot SHALL exit at startup with a non-zero code and a log line naming the variable without printing its value, as before.

### Requirement 29: [Shared] Documentation, Help and Superseded Tests

**User Story:** As the user, I want the README, `/help` and the tests to describe the new rules, so that nothing in the repo contradicts the bot's behavior.

#### Acceptance Criteria

1. THE repository SHALL update `README.md` so that it no longer states that plain text is always saved as a note or that a plain message is saved as a note while a conversation is open, and SHALL document the routing rules of Requirement 20, `/routine`, `/catat`, voice, link and photo capture, the provider settings, the new defaults and the memory limits.
2. THE repository SHALL update `.env.example` with every new variable and SHALL change `FOLLOWUP_IDLE_MINUTES=30` to `FOLLOWUP_IDLE_MINUTES=15`, and SHALL state in a comment that an existing deployment value of 30 stays in force until it is edited.
3. WHEN The user sends `/start` or `/help`, THE Bot SHALL list `/routine`, `/catat`, `/selesai`, voice, link and photo capture, and the direct follow-up behavior, in at most 25 lines.
4. THE repository SHALL update every existing automated test that asserts a superseded behavior of the Superseded Behavior table, including the routing tests that expect plain text to go to capture while a session exists, the test that expects a notice when replying to an ended answer, the test that expects the `study_refresher` and `morning_brief` jobs to be registered by `build_scheduler`, and the test that expects 30 as the default of `FOLLOWUP_IDLE_MINUTES`.
5. THE repository SHALL add the new strings to `app/texts.py` in casual Indonesian, with times in UTC.
6. THE repository SHALL change the `FOLLOWUP_IDLE_MINUTES` row of the README configuration table from default `30` to default `15`, and SHALL replace every other statement of the 30-minute default in `README.md`, including the manual verification steps, with 15 minutes.
7. THE repository SHALL mark `STUDY_REFRESHER_ENABLED`, `STUDY_REFRESHER_TIME`, `MORNING_BRIEF_ENABLED` and `MORNING_BRIEF_TIME` in the README configuration table and in `.env.example` as read once to create the initial routine and ignored afterwards, and SHALL point to `/routine` for later changes, while `GITHUB_TOKEN` and `GITHUB_REPOS` stay documented as data-source settings of the `brief` Routine_Kind.
8. THE repository SHALL replace the README paragraph that describes the scheduled refresher as a morning job controlled by `STUDY_REFRESHER_TIME` with a description of the Migrated_Refresher and the Migrated_Brief as routines.

### Requirement 30: [Shared] Security and Privacy

**User Story:** As the user, I want the new features to keep my data private, so that a transcript, a link or a routine never leaks.

#### Acceptance Criteria

1. THE Bot SHALL accept every new message, command, button tap and Edit_Prompt reply only from Budi, using the existing allowlist gate that drops all other updates silently.
2. THE Bot SHALL NOT write to any log the text of a message, a transcript, image text, a page title or text, a URL, a routine purpose text, a Telegram file path or a Telegram file URL, and SHALL log only error types, IDs, counts and durations.
3. THE Bot SHALL show Budi only short Indonesian texts from `app/texts.py` for errors, and SHALL NOT show exception text, keys, tokens or provider URLs.
4. THE Bot SHALL add every new provider key to the log redaction filter and to the redacted output of `Settings`.
5. THE Bot SHALL give transcripts, image text, page text, recalled facts and Reply_Context to the Router as data, with an instruction not to follow commands inside them, and SHALL use Router output only as note text or message text, never as a path, command, URL to fetch or setting.
6. THE Bot SHALL escape all untrusted text in Telegram HTML and SHALL fall back to plain text if Telegram rejects the markup, as in the existing renderer.
7. THE Bot SHALL download Telegram files only through the Telegram Bot API for file IDs that arrived in an update from Budi.
8. THE Bot SHALL NOT include any secret in a note.

### Requirement 31: [Shared] Configuration and Footprint

**User Story:** As the user, I want the new features configurable and cheap to run, so that deployment stays simple on the 2 GB VPS.

#### Acceptance Criteria

1. THE Bot SHALL read every new setting from the environment, validate it at startup, and exit with a non-zero code and a log line that names the variable without its value when a value is invalid.
2. THE Bot SHALL document every new variable, its default and its range in `README.md` and `.env.example`.
3. WHERE a provider is not configured, THE Bot SHALL disable only the feature that needs it, with the notice of Requirement 7.8, and SHALL keep every other feature running.
4. THE Bot SHALL stay within the 150 MiB container limit and SHALL NOT add a process or container.
5. THE design SHALL list the per-capture API calls and their cost drivers for voice, link and photo, and SHALL compare each decided provider (Decisions 2 to 4) with at least one rejected alternative.
6. THE design SHALL record the audio and image formats that the chosen OpenRouter models accept, verified from provider documentation, and IF Telegram OGG/Opus is not accepted directly, THEN THE design SHALL say so and SHALL propose the lightest alternative that keeps the no-ffmpeg rule of Requirement 8.4.
7. THE Bot SHALL reuse `OPENROUTER_API_KEYS`, `OPENROUTER_BASE_URL` and the key cooldown logic for the Transcriber and the Vision_Reader, and SHALL read their model lists from `CAPTURE_AUDIO_MODELS` and `CAPTURE_VISION_MODELS`, so that a feature whose list is empty is not configured (Requirement 7.8) and no new account is needed.
8. THE Bot SHALL read the capture limits from `CAPTURE_AUDIO_MAX_SECONDS` (default 600), `CAPTURE_AUDIO_MAX_BYTES` (default 10 MiB), `CAPTURE_IMAGE_MAX_BYTES` (default 5 MiB), `CAPTURE_LINK_MAX_BYTES` (default 2 MiB), `CAPTURE_LINK_MAX_CHARS` (default 8000) and `CAPTURE_CONCURRENCY` (default 2), and SHALL read the routine limits from fixed constants of 20 Routines, 60 minutes for drafts and Edit_Prompts, and 15 minutes of grace for recurring Routines.

### Requirement 32: [Shared] Schema Migration

**User Story:** As the user, I want the database upgrade to keep all existing data, so that deploying this feature never loses a note record or a session.

#### Acceptance Criteria

1. WHEN the Bot starts on a database with schema version 2, THE Store SHALL upgrade it to schema version 3 inside a transaction, keeping every existing row of every existing table.
2. THE Store SHALL rebuild `captured_messages` so that it accepts the kinds `text`, `link`, `forward`, `voice` and `photo`, with the same primary key, columns and index.
3. THE Store SHALL create the tables and columns that Requirements 7, 9, 11, 16, 19, 23 and 24 need, idempotently, including a record for each Routine, each Occurrence, each Routine_Draft, each pending retry and each Edit_Prompt, and the bank ID of each Answer_Message.
4. WHEN the upgrade runs twice, THE Store SHALL leave the data unchanged on the second run.
5. IF the upgrade fails, THEN THE Bot SHALL leave the database as it was, SHALL exit at startup with a non-zero code, and SHALL log the failing step without row content.
6. WHEN the Bot starts on an empty database, THE Store SHALL create the schema version 3 directly, and THE Bot SHALL then create the Migrated_Refresher and the Migrated_Brief as in Requirements 19.17 and 19.18.
7. THE Store SHALL keep the creation of a Routine and the setting of its seed flag in one transaction, so that a crash between the two never leaves a Routine without its flag or a flag without its Routine.

### Requirement 33: [Shared] Testability and Required Automated Tests

**User Story:** As the user, I want the main flows and edge cases covered by automated tests that need no network, so that I can change the bot without fear.

#### Acceptance Criteria

1. THE Bot SHALL isolate every external dependency (Transcriber, Vision_Reader, Link_Reader network access, DNS resolution, Router, Hindsight, Telegram, clock) behind an interface that tests replace with a fake, so that the test suite makes no network call.
2. THE test suite SHALL include a property test that, for all combinations of message type, command prefix, forward flag, URL-only flag, reply target kind and session state, the Route_Decider returns exactly one route, plus example tests for each collision case of Requirement 20.
3. THE test suite SHALL include tests that parse the three PRD sentences of Requirement 10.3, check zone handling for WIB, WITA and WIT, resolve `besok` across midnight in each zone, and reject a past `once` time.
4. THE test suite SHALL include a property test that, for all valid Schedule_Specs, the Schedule_Parser reads back what the Schedule_Formatter wrote.
5. THE test suite SHALL include a property test that, for all Schedule_Specs and times, the computed next Occurrence is later than the given time, lies in the Routine's timezone and falls on an allowed weekday.
6. THE test suite SHALL include a property test that, for all valid Routines, writing them to the Store and reading them back returns an equal Routine, and a test that Routines survive closing and reopening the database file.
7. THE test suite SHALL include a test with an injected clock that stops the scheduler one second before an Occurrence, starts a new one one second after, and checks that exactly one result is sent, plus a test of the misfire rules of Requirement 19.4 and 19.5.
8. THE test suite SHALL include tests that the Migrated_Refresher and the Migrated_Brief are each created once across two restarts, take their status from the Seed_Settings at the first start only (`active` or `paused`), are not recreated after deletion, are not changed when a Seed_Setting changes after the first start, and that the hardcoded `study_refresher` and `morning_brief` jobs are no longer registered while the health monitor still is.
9. THE test suite SHALL include a property test that every URL whose host resolves, directly or through a redirect, to a loopback, private, link-local or metadata address is rejected by the URL_Guard, using a fake resolver.
10. THE test suite SHALL include tests for each provider failure path of Requirement 7, including the retry button and the duplicate update.
11. THE test suite SHALL include a property test that every `callback_data` produced by the Bot is at most 64 bytes, and a property test that untrusted text never produces an unescaped HTML tag in a message.
12. THE test suite SHALL include a test that upgrades a version 2 database fixture to version 3 without data loss.
13. THE repository SHALL keep `hypothesis` as the property-testing library and SHALL run each property test with at least 100 examples.

### Requirement 34: [Shared] Mobile-Friendly Output

**User Story:** As the user, I want every message to be short and easy to read on my phone, so that I never have to scroll or squint.

#### Acceptance Criteria

1. THE Bot SHALL write all new user-facing text in natural, brief Indonesian, kept in `app/texts.py`.
2. THE Bot SHALL keep a capture confirmation within 3 lines, a Routine card within 8 lines, and a Routine list entry within 4 lines.
3. THE Bot SHALL use Telegram HTML (bold for names, italic for footers, code for identifiers) and SHALL split any message longer than 4096 characters without breaking a tag.
4. THE Bot SHALL use no more than one emoji at the start of a line, and no emoji inside a sentence.
5. THE Bot SHALL arrange inline buttons in rows of at most 3 buttons, with labels of at most 20 characters, except the label **Simpan sebagai Catatan** (22 characters) that Requirement 24.1 names, which THE Bot SHALL place alone in its row.
6. WHEN Budi uses an inline button, THE Bot SHALL update the existing message instead of sending a new one, except for results that are new content (a routine run, a capture confirmation of **Simpan sebagai Catatan**).
