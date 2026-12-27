# Implementation Plan: Daily Capture, Routines and Natural Ask

## Overview

Python 3.12 changes to the existing `gerbang-bot`. Pure logic (routing, cleaning, URL guard, schedule, parser, note rendering) goes into small modules with no Telegram or network imports. State lives in `bot.db` (schema version 3). Handlers stay thin and every external dependency (clock, Telegram, OpenRouter, Hindsight, DNS, HTTP) sits behind an interface that tests replace with a fake. Requirement numbers refer to `requirements.md` and property numbers to `design.md` in this spec.

The three feature groups can be built independently after the shared foundations: Group A (capture, tasks 5 to 9), Group C (natural `/ask`, task 10) and Group B (routines, tasks 11 to 15). Task 16 wires everything together and updates docs and superseded tests.

Notes for the implementer:

- Add no Python dependency. `hypothesis` is already in `requirements-dev.txt`; run every property test with at least 100 examples (Requirement 33.13).
- Write each property test with the comment `# Feature: daily-capture-routines-natural-ask, Property N: <text>`.
- Never log message content, transcripts, page text, keys or Telegram file URLs (Requirement 30). Reply with constants from `app/texts.py` only.
- Several tasks append to shared test files. Re-read a file before editing it and use targeted edits.

## Tasks

- [x] 1. Shared foundations
  - [x] 1.1 Add and change settings
    - Change `FOLLOWUP_IDLE_MINUTES` default from 30 to 15 (range 1 to 240) in `app/config.py` and set `.env.example` to 15.
    - Add `CAPTURE_AUDIO_MODELS`, `CAPTURE_VISION_MODELS`, `CAPTURE_AUDIO_MAX_SECONDS`, `CAPTURE_AUDIO_MAX_BYTES`, `CAPTURE_IMAGE_MAX_BYTES`, `CAPTURE_LINK_MAX_BYTES`, `CAPTURE_LINK_MAX_CHARS` and `CAPTURE_CONCURRENCY` to `Settings` with the defaults and ranges in `design.md`.
    - Keep parsing and validating `STUDY_REFRESHER_*` and `MORNING_BRIEF_*` so an invalid value still exits at startup. Invalid values raise `ConfigError(variable, problem)` without the value.
    - Add the new variables to `.env.example` with short comments. Add no new secret.
    - _Requirements: 28.1, 28.2, 28.5, 29.6, 31.1, 31.8_
  - [x] 1.2 Write property test for settings validation
    - **Property 5: Settings validation names the variable and never the value**
    - Test in `tests/test_config_capture.py`.
    - **Validates: Requirements 28.1, 28.2, 28.5, 31.1, 31.8**
  - [x] 1.3 Add clock, test fakes, shared texts and test configuration
    - Create `app/clock.py` with the `Clock` protocol and `SystemClock`. New modules take a `Clock` and never call `datetime.now()` directly.
    - Extend `tests/conftest.py` with a Hypothesis profile (`max_examples=100`, `deadline=None`, `HealthCheck.too_slow` suppressed) and the fakes: `FakeClock`, `FakeBot`, `FakeMessage`, `FakeQuery`, `FakeTranscriber`, `FakeVision`, `FakeRouter`, `FakeResolver`, and an `httpx.MockTransport` helper that records requests.
    - Add the new user-facing Indonesian texts to `app/texts.py` for capture, routines, session buttons, notices and help, including the first-answer hint (at most 100 characters) and the **Simpan sebagai Catatan** label.
    - _Requirements: 33.1, 34.1_

- [x] 2. Schema version 3 migration
  - [x] 2.1 Implement the v3 migration in `app/store.py`
    - Set `SCHEMA_VERSION = 3` and `CAPTURE_KINDS` to `text`, `link`, `forward`, `voice`, `photo`. Add `MigrationError` and `Store.transaction()` (`BEGIN IMMEDIATE`, commit or rollback, under the lock).
    - Implement `_migrate()`: empty database creates the v3 schema directly; otherwise ensure v2 tables exist, back up to `bot.db.pre-v3.bak` with the `sqlite3` backup API (skipped if present), turn foreign keys off, rebuild `captured_messages` with the wider `CHECK` (create new, copy, compare row counts, drop, rename, recreate index), create `routine`, `routine_run`, `routine_draft`, `routine_prompt` and `capture_retry`, add the three nullable `ask_answer_message` columns only when missing, set `user_version = 3`, commit, turn foreign keys on.
    - Any failure rolls back to version 2, logs the step name only and raises `MigrationError`. Running the migration twice is a no-op.
    - Update `app/capture/writer.py` `build_frontmatter` to accept the five kinds.
    - _Requirements: 1.1, 9.1, 9.2, 9.8, 32.1, 32.2, 32.3, 32.4, 32.5, 32.6, 32.7_
  - [x] 2.2 Write property test for the v3 migration
    - **Property 42: The v3 migration keeps every row and is idempotent**
    - Test in `tests/test_migration.py` with a `st_v2_database` strategy and a checked-in v2 fixture. Include the injected-failure case for each step.
    - **Validates: Requirements 32.1, 32.2, 32.3, 32.4**

- [x] 3. Routing and session logic (Group C core)
  - [x] 3.1 Implement `app/routing.py`
    - Define `MessageKind`, `ReplyTarget`, `Route`, `MessageFacts` and the pure `decide_route` with the rule order of the design. The module must not import `telegram`.
    - _Requirements: 20.1, 20.2, 20.3, 20.4, 20.5, 20.6, 20.7, 27.1, 27.2_
  - [x] 3.2 Write property test for total and deterministic routing
    - **Property 1: Routing is total, deterministic and matches the rule table**
    - Test in `tests/test_routing.py`, with an exhaustive product test over the facts domain and an independent reference implementation.
    - **Validates: Requirements 20.1, 20.6, 20.7**
  - [x] 3.3 Write property test for session dependence
    - **Property 2: Plain messages follow the session state, everything else does not**
    - Test in `tests/test_routing.py`.
    - **Validates: Requirements 20.2, 20.3, 22.3, 25.6**
  - [x] 3.4 Write property test for command and reply precedence
    - **Property 3: Command and reply precedence, captions are never questions**
    - Test in `tests/test_routing.py`.
    - **Validates: Requirements 20.4, 20.5, 23.1, 23.7, 27.1, 27.2, 16.5**
  - [x] 3.5 Add `session_is_active` and change the Ask_Session store API
    - Add `session_is_active` to `app/memory/history.py` and remove `route_text_message` and `MessageRoute`. Idle time is measured from `last_active_at`, which only `append_turn` updates.
    - Make `get_ask_session` non-destructive. Add `expire_ask_session(now, idle) -> ExpiredSession | None` (deletes session and turns once), `last_answer_message_id`, `get_answer_record` and the `AnswerRecord` and `ExpiredSession` records.
    - Make `open_ask_session` and `append_turn` record `bank_id`, `turn_seq` and `question_message_id` per answer message. Keep `purge_ask_data` for the silent startup purge and 30-day answer-id retention.
    - _Requirements: 23.4, 24.3, 25.4, 25.5, 25.7, 28.3, 28.4_
  - [x] 3.6 Write property test for the shared activity function
    - **Property 4: One shared activity function with an inclusive boundary**
    - Test in `tests/test_session_logic.py`.
    - **Validates: Requirements 28.3, 28.4**

- [x] 4. Checkpoint: foundations
  - Run the full test suite and make sure it passes, except for the known superseded tests listed in task 16.2. Ask the user if questions arise.

- [x] 5. Capture helpers (Group A pure logic)
  - [x] 5.1 Implement `app/capture/cleaning.py`
    - Implement `extract_urls` (http, https and bare `www.` normalized to `https://`, trailing punctuation stripped, order kept), `is_url_only`, `normalize_text` (idempotent), `excerpt`, `one_line`, `accept_cleanup`, `limit_sentences`, `limit_lines` and `fit_confirmation`.
    - _Requirements: 3.3, 3.4, 3.5, 4.1, 4.2, 4.4, 5.4, 6.1, 20.3_
  - [x] 5.2 Write property test for URL extraction
    - **Property 6: URL extraction and URL-only detection**
    - Test in `tests/test_cleaning.py`.
    - **Validates: Requirements 4.1, 4.4, 20.3**
  - [x] 5.3 Write property test for bounded outputs
    - **Property 10: Rendered outputs stay within their bounds**
    - Test in `tests/test_cleaning.py`.
    - **Validates: Requirements 3.5, 4.2, 5.4, 6.1, 19.12, 21.4, 34.2**
  - [x] 5.4 Write property test for transcript cleanup fallback
    - **Property 11: Transcript cleanup falls back to the raw text**
    - Test in `tests/test_cleaning.py`.
    - **Validates: Requirements 3.3, 3.4**
  - [x] 5.5 Implement `app/capture/notes.py`
    - Implement `render_note(kind, message_id, captured_at, body)` for `text`, `forward`, `voice`, `link` and `photo` with the bodies in the design. Pass every frontmatter value through `one_line` and `json.dumps`. Keep the path `notes/YYYY/YYYY-MM-DD-HHMM-tg<id>.md` and never build it from provider output.
    - _Requirements: 1.1, 1.2, 2.1, 4.2, 30.5, 30.8_
  - [x] 5.6 Write property test for note rendering
    - **Property 12: Notes render, parse back and stay inside the vault**
    - Test in `tests/test_notes.py`.
    - **Validates: Requirements 1.1, 1.2, 2.1, 4.2, 30.5**

- [x] 6. Link reader and URL guard
  - [x] 6.1 Implement `app/capture/links.py`
    - Implement `is_public_ip`, `check_url` with an injected `Resolver`, `LinkReader.fetch` and `parse_html`.
    - Enforce scheme, port, userinfo and authority rules. Connect to the first validated IP with `Host` and `sni_hostname` set. Use `trust_env=False`, follow at most 5 redirects by hand and re-validate every hop. Stop reading at `CAPTURE_LINK_MAX_BYTES`, apply a 15-second total timeout and allow only `text/html`, `application/xhtml+xml` and `text/plain`.
    - `parse_html` uses `html.parser`, skips non-content tags, prefers `article` or `main`, extracts title and meta description and sets `looks_js_only` under 200 characters. Status is `ok` at 200 characters or more, `partial` with a title or description, otherwise `failed`.
    - _Requirements: 4.2, 4.5, 4.6, 4.7, 4.8, 4.9, 4.11, 4.12_
  - [x] 6.2 Write property test for the URL guard
    - **Property 7: The URL guard accepts only public http and https targets**
    - Test in `tests/test_url_guard.py` with `st_ip` drawn from blocked and public ranges and a `FakeResolver`.
    - **Validates: Requirements 4.5, 4.6**
  - [x] 6.3 Write property test for safe fetching
    - **Property 8: Fetching never reaches an unsafe hop and never exceeds its limits**
    - Test in `tests/test_url_guard.py` with `httpx.MockTransport` and `st_redirect_chain`.
    - **Validates: Requirements 4.7, 4.8**
  - [x] 6.4 Write property test for HTML extraction
    - **Property 9: HTML extraction is clean, and the fetch status follows the text length**
    - Test in `tests/test_cleaning.py` with `st_html`.
    - **Validates: Requirements 4.2, 4.12**

- [x] 7. Providers
  - [x] 7.1 Extend `app/ai/openrouter.py`
    - Let `chat()` accept content-part messages and optional `models` and `timeout` overrides, keeping current behavior for existing callers.
    - Add `transcribe()` that posts multipart `file`, `model`, optional `language` and `prompt` to `/audio/transcriptions`, reads `text`, tries the next model on HTTP 400 or 404 and shares key rotation and cooldown with `chat()`. An empty `text` is a valid no-speech result. One logical call counts as one request.
    - _Requirements: 3.8, 3.9, 5.10, 5.11, 7.5_
  - [x] 7.2 Implement `app/capture/providers.py`
    - Define the `Transcriber` and `VisionReader` protocols, `VisionResult`, `OpenRouterTranscriber`, `OpenRouterVisionReader` and `parse_vision_output` (an unparseable reply becomes the description alone). Prompts treat caption and image text as data, never instructions.
    - _Requirements: 3.9, 5.5, 5.11, 30.5_
  - [x] 7.3 Write unit tests for the router additions and providers
    - Cover multipart construction, model fallback on 400, empty transcript, key cooldown, one-call accounting, and `parse_vision_output` edge cases. Use fakes and `httpx.MockTransport`.
    - _Requirements: 3.8, 3.9, 5.10, 7.5_

- [x] 8. Capture service and handlers
  - [x] 8.1 Implement `CaptureQueue` and media pre-checks
    - `CaptureQueue` uses a semaphore with FIFO order and refuses a key already in flight. Add the audio and image pre-checks and `pick_photo_size`.
    - _Requirements: 3.6, 5.2, 5.3, 5.8, 5.9, 8.1_
  - [x] 8.2 Write property test for media pre-checks
    - **Property 15: Media pre-checks accept exactly the allowed inputs and send audio unchanged**
    - Test in `tests/test_capture_service.py`.
    - **Validates: Requirements 3.6, 3.9, 5.2, 5.3, 5.8**
  - [x] 8.3 Write property test for bounded concurrency
    - **Property 16: Capture concurrency is bounded and FIFO**
    - Test in `tests/test_capture_service.py`.
    - **Validates: Requirements 8.1, 5.9**
  - [x] 8.4 Implement `CaptureService`, retry and capture handlers
    - Create `app/capture/service.py` with `save_text`, `capture_voice`, `capture_link` and `capture_photo` following the common skeleton: duplicate check, pre-checks, progress message within 3 seconds, queued work under `asyncio.timeout(120)`, download, provider call, `atomic_write`, `insert_capture`, edit the progress message into a confirmation with **Hapus** (fall back to a new message), and free buffers in `finally`.
    - Voice: one transcription and one cleanup call, raw transcript kept. Link: all URLs listed, first URL fetched, a failed or partial fetch still saves a `link` note with the right `fetch_status`. Photo: largest allowed size, caption fallback on provider failure. Forwarded text with a URL is a `forward` note and is not fetched.
    - Create `app/capture/retry.py` for the `cr:<message_id>` button using the `capture_retry` table, with in-flight protection, and a `/catat` handler in `app/capture/handlers.py` that parses `^/catat(@\w+)?[ \t\r\n]*(.*)$` with `DOTALL`, keys the note by the command message id and never touches the session.
    - Missing providers say the feature is not set up while text and links keep working.
    - _Requirements: 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 2.2, 2.3, 3.1, 3.2, 3.7, 4.3, 4.9, 4.10, 5.1, 5.6, 5.7, 6.1, 6.2, 6.3, 6.4, 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7, 7.8, 8.2, 8.3, 8.4, 8.5, 26.1, 26.2, 26.3, 26.4, 26.5_
  - [x] 8.5 Write property test for idempotent capture
    - **Property 13: Capturing the same message twice changes nothing**
    - Test in `tests/test_capture_service.py`.
    - **Validates: Requirements 1.4, 24.4, 26.5**
  - [x] 8.6 Write property test for empty derived text
    - **Property 14: Empty derived text saves nothing**
    - Test in `tests/test_capture_service.py`.
    - **Validates: Requirements 1.7, 3.7, 26.3**
  - [x] 8.7 Write property test for failure texts and log hygiene
    - **Property 18: Failures show fixed texts and leak nothing**
    - Test in `tests/test_capture_service.py` using `caplog`.
    - **Validates: Requirements 7.1, 30.2, 30.3**
  - [x] 8.8 Write property test for `/catat`
    - **Property 39: `/catat` keeps the user's text**
    - Test in `tests/test_capture_service.py`.
    - **Validates: Requirements 26.1, 26.2, 26.3, 26.4**
  - [x] 8.9 Write example tests for capture flows
    - Cover voice, link (ok, partial, failed) and photo (ok, failed with caption, failed without caption) end to end with fakes, the progress-then-edit sequence and its fallback, each failure path of Requirement 7 including the retry double tap, single-call accounting, and a `tracemalloc` proxy test (10 MiB audio and 5 MiB photo stay under 40 MiB of peak allocations).
    - _Requirements: 3.1, 3.2, 3.7, 4.9, 4.12, 5.6, 5.7, 6.2, 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7, 7.8, 8.3, 33.10_

- [x] 9. Checkpoint: capture (Group A)
  - Run the full test suite and make sure the capture tests pass. Ask the user if questions arise.

- [x] 10. Natural `/ask` handlers (Group C)
  - [x] 10.1 Update `/ask`, follow-up, session buttons and `/selesai`
    - In `app/memory/ask.py`, send the answer as a reply to the question, attach **Akhiri Obrolan** and **Simpan sebagai Catatan** to the last chunk only, append the first-answer hint once, remove the buttons from the previous answer, split a `retrieve_banks(question, reader, banks)` out of `retrieve()` for reuse by routines, and name at most 5 searched banks in the no-facts notice followed by `dan N lainnya`.
    - In `app/memory/followup.py`, serve reply-based and plain follow-ups with one code path, put the single **Simpan sebagai Catatan** button (`aq:f`) on failure notices without adding a turn, and add `reopen_handler` that seeds a turn from the replied answer text (cut to 1500 characters), keeps the stored bank id, replaces the session only on success and sends a one-line continue notice.
    - Create `app/memory/session_ui.py` for `aq:e:<sid8>`, `aq:n:<sid8>` and `aq:f`: a stale session prefix changes nothing, saving as a note uses the stored turn text and leaves `last_active_at` unchanged, and a second tap says it is already saved.
    - Update `selesai_command` to send its confirmation with `disable_notification=True` and remove the buttons.
    - _Requirements: 21.1, 21.2, 21.3, 21.4, 22.1, 22.2, 22.4, 22.5, 22.6, 23.2, 23.3, 23.4, 23.5, 23.6, 24.1, 24.2, 24.3, 24.4, 24.5, 24.6, 24.7, 24.8, 25.1, 25.2_
  - [x] 10.2 Write property test for reopening
    - **Property 36: Reopening carries the bank and leaves exactly one session**
    - Test in `tests/test_session_logic.py`.
    - **Validates: Requirements 21.3, 23.2, 23.3, 23.4**
  - [x] 10.3 Write property test for stale buttons
    - **Property 38: Buttons of an old session cannot act on the current one**
    - Test in `tests/test_session_logic.py`.
    - **Validates: Requirements 24.5**
  - [x] 10.4 Implement `app/dispatch.py`
    - Add `build_facts` (reply target lookup order: active quiz message, `routine_prompt`, `ask_answer_message`, otherwise OTHER or NONE) and the single non-command `MessageHandler` coroutine registered with `block=False`. Call `decide_route` once and hand off to quiz grading, routine input, follow-up, reopen, capture or the unsupported notice. Serialize follow-up turns with a per-chat `asyncio.Lock`.
    - Remove `QuizReplyFilter` and `FollowupReplyFilter` so routing rules exist in one place.
    - _Requirements: 8.2, 20.1, 20.6, 22.3, 27.1, 27.2, 27.3, 27.4_
  - [x] 10.5 Write example tests for routing and the ask flow
    - Drive the real `dispatch` handler with fake updates for each collision of Requirement 20, the first-answer hint appearing once, buttons only on the last chunk, silent `/selesai`, and **Simpan sebagai Catatan** keeping `last_active_at` unchanged.
    - _Requirements: 20.2, 20.3, 20.4, 20.5, 21.2, 22.1, 24.1, 24.2, 24.3, 25.1, 33.2_

- [x] 11. Routine model and schedule (Group B core)
  - [x] 11.1 Implement `app/routines/model.py`
    - Define `ScheduleSpec`, `BankScope`, `Routine`, `RoutineDraft`, enums, the routine constants (20 routines, 60-minute drafts and prompts, 15-minute grace, 24-hour one-time grace) and `validate_routine`.
    - _Requirements: 9.1, 9.3, 9.4, 9.5, 9.7, 9.10, 9.11, 31.8_
  - [x] 11.2 Write property test for routine validation
    - **Property 19: Routine validation matches the rules**
    - Test in `tests/test_routine_model.py` with `st_routine`.
    - **Validates: Requirements 9.1, 9.3, 9.4, 9.5, 9.10**
  - [x] 11.3 Implement `app/routines/schedule.py`
    - Implement `next_occurrence` using local wall time and `zoneinfo` converted to UTC (a DST gap resolves to the first valid instant after the gap, an ambiguous time takes `fold=0`), `format_schedule`, `format_relative` and `classify_lateness`.
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 14.2, 19.4, 19.5, 19.6, 19.7_
  - [x] 11.4 Write property test for next occurrence
    - **Property 25: Next occurrence is correct, minimal and zone-based**
    - Test in `tests/test_schedule.py` against an independent reference, also under varying `TZ` values.
    - **Validates: Requirements 14.2, 19.6, 19.7**
  - [x] 11.5 Write property test for relative day labels
    - **Property 26: Relative day labels**
    - Test in `tests/test_schedule.py`.
    - **Validates: Requirements 12.4**
  - [x] 11.6 Write property test for the lateness policy
    - **Property 27: The lateness policy**
    - Test in `tests/test_schedule.py`.
    - **Validates: Requirements 19.4, 19.5**

- [x] 12. Natural-language routine parser
  - [x] 12.1 Implement `app/routines/parser.py`
    - Implement `parse_routine_text(text, now, default_tz, banks)` with the zone, repeat pattern, time, kind, bank phrase and purpose extraction rules, returning `Draft`, `PastTime`, `UnknownBank` or `NeedsHelp`. It never raises. Add the optional Router JSON assist, validated with `validate_routine`, with `AIUnavailable` mapped to the AI-unavailable notice. Only `/routine baru` text and Edit_Prompt replies may reach the parser.
    - _Requirements: 9.9, 10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 10.7, 10.8, 10.9, 10.10, 10.11, 10.12, 10.13, 10.14_
  - [x] 12.2 Write property test for the schedule text round trip
    - **Property 22: Schedule text round trips**
    - Test in `tests/test_schedule.py` with `st_schedule_spec`.
    - **Validates: Requirements 12.1, 12.3**
  - [x] 12.3 Write property test for parser totality
    - **Property 23: The parser is total and every draft is valid**
    - Test in `tests/test_routine_parser.py`.
    - **Validates: Requirements 9.9, 10.1, 10.7, 10.10**
  - [x] 12.4 Write property test for parser semantics
    - **Property 24: Parser semantics for zones, relative days, banks and kinds**
    - Test in `tests/test_routine_parser.py`, including the three PRD sentences of Requirement 10.3 and `besok` across midnight in WIB, WITA and WIT.
    - **Validates: Requirements 10.2, 10.3, 10.4, 10.5, 10.6, 10.8, 10.9, 10.13, 10.14**

- [x] 13. Routine persistence, engine, runner and seed
  - [x] 13.1 Implement `app/routines/repo.py`
    - SQLite access for routines, drafts, prompts, the run log and capture retries: create, read, update, delete, list, `due_routines`, `claim_occurrence` (one transaction that checks `next_run_at`, inserts `OR IGNORE` into `routine_run` and advances the next occurrence or marks a `once` routine done), housekeeping purges and the 20-routine limit. Ids come from `AUTOINCREMENT`.
    - _Requirements: 9.1, 9.2, 9.6, 9.7, 9.8, 13.7, 17.1, 17.2, 19.3_
  - [x] 13.2 Write property test for routine persistence
    - **Property 20: Stored routines round trip**
    - Test in `tests/test_routine_model.py`, including closing and reopening the database file.
    - **Validates: Requirements 9.2, 9.8**
  - [x] 13.3 Write property test for ids and the limit
    - **Property 21: Routine ids are never reused and the limit holds**
    - Test in `tests/test_routine_model.py`.
    - **Validates: Requirements 9.1, 9.7**
  - [x] 13.4 Implement `app/routines/engine.py`
    - Implement `RoutineEngine.tick(now)` under one lock: select due routines, claim each occurrence, classify lateness, enqueue `run` and `run_late`, record `skipped` and send one missed notice for a `once` routine later than 24 hours. Process at most one occurrence per routine per tick. Add `start()` (mark leftover `claimed` rows failed with detail `interrupted`, run one tick), `sweep_sessions` (call `expire_ask_session`, remove the keyboard and send one silent line) and the housekeeping purges.
    - Pause sets `next_run_at` to null and resume sets it to the next occurrence after now, or refuses for an elapsed `once`.
    - _Requirements: 14.1, 14.2, 14.3, 19.1, 19.2, 19.3, 19.4, 19.5, 19.6, 25.3, 25.4, 25.5_
  - [x] 13.5 Write property test for exactly-once execution
    - **Property 28: Occurrences are sent exactly once across ticks and restarts**
    - Test in `tests/test_routine_engine.py` as a stateful simulation with `FakeClock`, a recording runner and engines rebuilt on the same database file.
    - **Validates: Requirements 14.1, 19.1, 19.2, 19.3, 19.4, 19.5, 19.6**
  - [x] 13.6 Write property test for pause, resume and manual runs
    - **Property 29: Pause, resume and manual runs**
    - Test in `tests/test_routine_engine.py`.
    - **Validates: Requirements 14.2, 14.4, 15.2**
  - [x] 13.7 Implement `app/routines/runner.py`
    - One worker drains an `asyncio.Queue`, so routines run one at a time in due order and one failure never stops the worker. Implement the four kinds: `reminder` (no Router, no Hindsight), `memory` (`retrieve_banks`, one Router call, at most 12 lines, `Sumber:` footer from banks actually used, a clear message when nothing is found), `study` (existing scheduled refresher logic with the Active Matkul and fallback) and `brief` (`build_morning_brief`, still reading `GITHUB_TOKEN` and `GITHUB_REPOS`).
    - Add `header_suffix` to `render_refresher` and `format_brief` for the `· manual` and `(terlambat)` markers. A manual run never changes routine state or the run log, runs even when paused, and a second tap while running answers "sedang berjalan". Retry Telegram sends up to 3 times within 5 minutes on `RetryAfter`, `TimedOut` and `NetworkError`; `BadRequest` and `Forbidden` fail at once. A runner never writes notes or Hindsight and never opens a session.
    - _Requirements: 15.1, 15.2, 15.3, 15.4, 15.5, 19.8, 19.9, 19.10, 19.11, 19.12, 19.13, 19.14, 19.15, 19.16, 19.23, 19.24_
  - [x] 13.8 Write property test for runner isolation and retries
    - **Property 30: One routine's failure does not stop the others, and Telegram retries are bounded**
    - Test in `tests/test_routine_engine.py`.
    - **Validates: Requirements 19.8, 19.15**
  - [x] 13.9 Implement `app/routines/seed.py` and update the scheduler
    - Implement `seed_default_routines` that, per seed, creates the routine and its `routine_seed_*_done` setting in one transaction: `Refresher pagi` (`study`, Monday to Friday at `STUDY_REFRESHER_TIME`, WITA) and `Brief pagi` (`brief`, Monday to Friday at `MORNING_BRIEF_TIME`, WITA), each `active` or `paused` from its enabled flag at the first start only. Log one info line naming a still-set env variable as ignored, never its value. A deleted seed is never recreated.
    - Change `app/scheduler.py` to register only the health monitor and `routine_tick` (`IntervalTrigger(seconds=30)`, `max_instances=1`, `coalesce=True`) and remove the old refresher and brief jobs and ids.
    - _Requirements: 17.5, 19.17, 19.18, 19.19, 19.20, 19.21, 19.22, 32.7_
  - [x] 13.10 Write property test for seeding
    - **Property 31: Seeding is idempotent and independent of later environment values**
    - Test in `tests/test_seed.py`.
    - **Validates: Requirements 17.5, 19.17, 19.18, 19.19**
  - [x] 13.11 Write property test for retention windows
    - **Property 40: Retention windows**
    - Test in `tests/test_routine_engine.py` covering drafts, prompts, capture retries, answer ids, `done` once-routines and run-log rows.
    - **Validates: Requirements 7.2, 13.7, 25.7**
  - [x] 13.12 Write property test for session expiry notices
    - **Property 37: Session expiry sends at most one notice, within 60 seconds**
    - Test in `tests/test_session_logic.py` driving `RoutineEngine.sweep_sessions` with a `FakeClock`.
    - **Validates: Requirements 25.3, 25.4, 25.5**

- [x] 14. Routine UI and handlers
  - [x] 14.1 Implement `app/routines/ui.py` and HTML splitting
    - Render the list (at most 4 lines per entry, ordered active by next occurrence, then paused, then done, one numbered button per routine in rows of 3), the routine card and draft card (at most 8 lines), the edit menu (**Jadwal** and **Nama** for all, **Prompt** for `reminder` and `memory`, **Bank** for `memory` only) and the callback data builders and parsers (ASCII, at most 64 bytes). Escape every untrusted string. Keep keyboards at most 3 buttons per row and labels at most 20 characters, except **Simpan sebagai Catatan** alone in its row. Add `split_telegram_html` for messages over 4096 characters without breaking tags.
    - _Requirements: 11.1, 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 16.1, 18.2, 34.2, 34.3, 34.4, 34.5_
  - [x] 14.2 Write property test for mobile layout
    - **Property 34: Lists, cards and keyboards fit the mobile layout**
    - Test in `tests/test_routine_ui.py`.
    - **Validates: Requirements 11.1, 13.1, 13.2, 34.5**
  - [x] 14.3 Write property test for callback data size
    - **Property 35: Callback data fits in 64 bytes**
    - Test in `tests/test_routine_ui.py`.
    - **Validates: Requirements 18.2, 24.7**
  - [x] 14.4 Write property test for escaping untrusted text
    - **Property 17: Untrusted text never produces markup**
    - Test in `tests/test_notes.py`, covering capture confirmations, cards and list entries.
    - **Validates: Requirements 6.5, 13.6, 30.6**
  - [x] 14.5 Write property test for HTML splitting
    - **Property 41: Telegram messages are split without breaking tags**
    - Test in `tests/test_routine_ui.py`.
    - **Validates: Requirements 19.12, 34.3**
  - [x] 14.6 Implement `app/routines/handlers.py`
    - Implement `/routine` (list), `/routine baru <teks>` (draft card with **Simpan**, **Ubah**, **Batal**) and the `rt:` and `rd:` callbacks. Call `query.answer()` first, then edit the same message. A deleted routine, expired draft, stale button or expired prompt says so, changes nothing and refreshes the list when relevant. Implement pause, resume, run now, edit (Edit_Prompts sent with `ForceReply`, stored in `routine_prompt`, valid 60 minutes, kept after an invalid reply, recompute `next_run_at` and reactivate a `done` once-routine with a future time), delete with confirmation, and re-saving a draft once only.
    - Hook `ROUTINE_INPUT` replies from `dispatch` into the handler. Accept buttons and replies only from the allowlisted user.
    - _Requirements: 10.1, 10.7, 10.8, 10.11, 11.1, 11.2, 11.3, 11.4, 11.5, 11.6, 11.7, 13.1, 14.1, 14.2, 14.3, 14.4, 15.1, 15.5, 16.1, 16.2, 16.3, 16.4, 16.5, 16.6, 16.7, 17.1, 17.2, 17.3, 17.4, 18.1, 18.3, 18.4, 34.6_
  - [x] 14.7 Write property test for drafts
    - **Property 32: Drafts save once and expire at 60 minutes**
    - Test in `tests/test_routine_engine.py`, also across closing and reopening the database.
    - **Validates: Requirements 11.3, 11.6, 11.7**
  - [x] 14.8 Write property test for edits
    - **Property 33: Valid edits apply, invalid edits change nothing**
    - Test in `tests/test_routine_engine.py`.
    - **Validates: Requirements 16.3, 16.4, 16.6**

- [x] 15. Checkpoint: routines and natural ask
  - Run the full test suite and make sure all new tests pass. Ask the user if questions arise.

- [x] 16. Wiring, documentation and superseded tests
  - [x] 16.1 Wire everything in `app/main.py`
    - Build `Store`, `CaptureService`, providers, `LinkReader`, `RoutineEngine` and `RoutineRunner` in `build_application`. Startup order in `post_init`: migrated store, silent `purge_ask_data`, `seed_default_routines`, `RoutineEngine.start()`, then `scheduler.start()`.
    - Register command handlers (`/routine`, `/catat`, `/selesai` and the existing ones), then callback handlers (`del:`, `mk:`, `rt:`, `rd:`, `aq:`, `cr:`), then the single `dispatch` message handler and the unknown-command handler. Voice, audio, photo and image documents are no longer unsupported.
    - Update `/help` to list `/routine`, `/catat`, `/selesai`, voice, link and photo capture and direct follow-up in at most 25 lines.
    - _Requirements: 8.2, 18.4, 19.1, 20.6, 29.3, 30.1, 32.6, 32.7_
  - [x] 16.2 Update the superseded tests
    - Change `tests/test_routing_followup.py` (plain text during a session follows up, a reply to an ended answer reopens), `tests/test_followup.py` (the ended notice moves to the empty Reply_Context case), `tests/test_properties_followup.py` (default 15, filter-based routing properties replaced by Properties 1 to 3), `tests/test_store_followup.py` (reads no longer delete an expired session), `tests/test_scheduler.py` (jobs are the health monitor and the routine tick), `tests/test_capture.py` and `tests/test_main_startup.py` (new handler registration, voice and photo supported) and `tests/test_config_logging.py` (new settings).
    - _Requirements: 29.4, 29.5_
  - [x] 16.3 Update README, `.env.example` and the manual checklist
    - Replace the rule "plain text is always a note" with the new session-based rule, update the `FOLLOWUP_IDLE_MINUTES` row and `.env.example` to 15, document the new `CAPTURE_*` variables, `/routine`, `/catat`, voice, link and photo capture, and the Migrated_Refresher and Migrated_Brief as routines (including the change that `STUDY_REFRESHER_ENABLED` now sets only the initial status). Add the five manual checks from the design: a real voice note, a screenshot and a JavaScript-only link, a routine created two minutes ahead with a restart before it fires, `docker stats --no-stream` during two simultaneous voice captures, and 15 minutes idle ending a session.
    - _Requirements: 28.1, 29.1, 29.2, 29.6, 29.7, 29.8, 31.2, 31.3_
  - [x] 16.4 Write integration tests for the full wiring
    - Build the real application with a fake token and feed real `Update` objects: capture of each kind with the Hapus button, the natural-follow-up flow with a note forced through `/catat`, the `/routine` create, list, pause, run and delete flow, a restart that keeps routines and fires a due one once, seed behavior across two restarts, and a non-allowlisted user being dropped.
    - _Requirements: 20.2, 20.3, 27.1, 30.1, 33.2, 33.3, 33.7, 33.8_

- [x] 17. Final checkpoint
  - Run the full test suite and make sure everything passes. Report the manual deployment checks from task 16.3 that remain for the VPS. Ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional test tasks (property tests, example tests and integration tests). Task 16.2 is required because the superseded tests would otherwise fail against the new behavior.
- Checkpoints (tasks 4, 9, 15 and 17) have no sub-tasks and are run after the tasks before them.
- Manual checks that need real services (a real voice note, `docker stats`, a restart during a routine) are listed in task 16.3 and cannot be automated.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1", "1.3", "2.1", "3.1"] },
    { "id": 1, "tasks": ["1.2", "2.2", "3.2", "3.3", "3.4", "3.5", "5.1", "7.1", "11.1"] },
    { "id": 2, "tasks": ["3.6", "5.2", "5.3", "5.4", "5.5", "6.1", "7.2", "8.1", "11.2", "11.3", "13.1"] },
    { "id": 3, "tasks": ["4", "5.6", "6.2", "6.3", "6.4", "7.3", "8.2", "8.3", "8.4", "11.4", "11.5", "11.6", "12.1", "13.2", "13.3", "13.4", "14.1"] },
    { "id": 4, "tasks": ["8.5", "8.6", "8.7", "8.8", "8.9", "10.1", "12.2", "12.3", "12.4", "13.5", "13.6", "14.2", "14.3", "14.4", "14.5"] },
    { "id": 5, "tasks": ["9", "10.2", "10.3", "10.4", "13.7", "13.11", "13.12"] },
    { "id": 6, "tasks": ["10.5", "13.8", "13.9", "14.6"] },
    { "id": 7, "tasks": ["13.10", "14.7", "14.8"] },
    { "id": 8, "tasks": ["15"] },
    { "id": 9, "tasks": ["16.1"] },
    { "id": 10, "tasks": ["16.2", "16.3", "16.4"] },
    { "id": 11, "tasks": ["17"] }
  ]
}
```
