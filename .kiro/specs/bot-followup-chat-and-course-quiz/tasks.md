# Implementation Plan: Follow-up Chat and Course Quiz

## Overview

Python 3.12 changes to the existing `gerbang-bot`. Pure logic goes into small testable modules (`app/memory/history.py`, `app/study/courses.py`), state goes into `bot.db`, and Telegram handlers stay thin. Requirement numbers refer to `requirements.md` in this spec. Property numbers refer to `design.md`.

## Tasks

- [x] 1. Configuration, texts and test scaffolding
  - [x] 1.1 Add follow-up settings
    - Add `followup_max_turns` (`FOLLOWUP_MAX_TURNS`, default 5, range 1 to 10) and `followup_idle_minutes` (`FOLLOWUP_IDLE_MINUTES`, default 30, range 1 to 240) to `Settings`.
    - Give `_get_int` an optional `maximum`. Out-of-range or non-integer values raise `ConfigError(variable, problem)` without the value.
    - Add both variables to `.env.example` and the README configuration table.
    - _Requirements: 4.1, 4.4, 4.7_
  - [x] 1.2 Write property test for settings validation
    - **Property 14: Invalid follow-up settings are rejected without echoing the value**
    - Test `test_followup_settings_validation` in `tests/test_properties_followup.py`.
    - **Validates: Requirements 4.7**
  - [x] 1.3 Add texts and property test scaffolding
    - Add `hypothesis` to `requirements-dev.txt`. Do not touch `requirements.txt`.
    - Create `tests/test_properties_followup.py` and `tests/test_properties_courses.py` with imports, a shared Hypothesis profile (`max_examples=100`, no deadline) and a header comment. Later tasks append to these files with targeted edits.
    - Add Indonesian texts to `app/texts.py`: `FOLLOWUP_ENDED`, `FOLLOWUP_CLOSED`, `FOLLOWUP_NONE`, `REWRITE_SYSTEM_PROMPT`, `ASK_FOLLOWUP_SYSTEM_PROMPT`, `MATKUL_PICKER_TITLE`, `MATKUL_ACTIVE_SET`, `MATKUL_STALE`, `MATKUL_LIST_INCOMPLETE`, `MATKUL_LIST_UNREADABLE`, `MATKUL_WORKING`, `STUDY_MATKUL_EMPTY`, `STUDY_MATKUL_PENDING`, `STUDY_SCOPE_LINE` (`📘 Matkul: {label}`) and `SCOPE_ALL_LABEL` (`Semua Matkul`).
    - Update `HELP_TEXT` with `/matkul`, `/selesai` and one line saying that replying to an `/ask` answer continues the conversation.
    - _Requirements: 14.1, 14.2, 15.3, 15.4_

- [x] 2. History module (pure functions)
  - [x] 2.1 Implement `app/memory/history.py`
    - Define `Turn`, `AnswerState` (`ACTIVE`, `ENDED`, `UNKNOWN`) and `MessageRoute` here so `store.py` can import them without a cycle.
    - Implement `truncate_answer` (1500 chars), `window_turns`, `budget_turns` (6000 chars, whole turns only), `is_expired` (strictly greater than the idle limit), `clean_rewrite` (first usable line, quotes stripped, max 300 chars, fallback when empty) and `route_text_message`.
    - _Requirements: 2.1, 2.2, 2.3, 2.5, 3.2, 4.1, 4.2, 4.3, 4.4_
  - [x] 2.2 Write property test for the history window
    - **Property 1: History window respects turn and character limits**
    - Test `test_history_window_limits` in `tests/test_properties_followup.py`.
    - **Validates: Requirements 4.1, 4.2**
  - [x] 2.3 Write property test for message routing
    - **Property 4: Message routing is total and follows the rules**
    - Test `test_message_routing_total_and_correct` in `tests/test_properties_followup.py`.
    - **Validates: Requirements 2.1, 2.2, 2.3, 2.5**
  - [x] 2.4 Write property test for rewrite cleaning
    - **Property 5: A rewrite always yields a usable query**
    - Test `test_clean_rewrite_always_usable` in `tests/test_properties_followup.py`.
    - **Validates: Requirements 3.2**

- [x] 3. Store extensions
  - [x] 3.1 Add schema version 2, settings and scoped history reset
    - Add `bot_setting`, `ask_session` (single row, `CHECK (id = 1)`), `ask_turn` and `ask_answer_message` to the schema with `CREATE TABLE IF NOT EXISTS`. Bump `SCHEMA_VERSION` to 2. Existing tables stay unchanged.
    - Add `get_setting`, `set_setting` and `reset_study_history_for(bank_id, memory_ids)` (chunks of 500 IDs).
    - _Requirements: 10.2, 13.1, 13.3, 15.1_
  - [x] 3.2 Add the follow-up session API
    - Implement `open_ask_session` (replaces any session, applies `truncate_answer`, records message IDs, purges old IDs), `get_ask_session` (deletes an expired session and its text), `get_turns`, `append_turn` (keeps only the newest `max_turns`, refreshes `last_active_at`), `end_ask_session`, `answer_message_state` and `purge_ask_data` (expired sessions, and message IDs older than 30 days).
    - Ending, replacing or expiring a session deletes `ask_turn` rows but keeps `ask_answer_message` rows.
    - _Requirements: 1.1, 1.2, 2.6, 3.5, 3.6, 4.1, 4.3, 4.5, 4.6, 5.1, 15.1_
  - [x] 3.3 Write unit tests for the store additions
    - Schema opens twice on the same file, `user_version` is 2, new tables exist, `ask_turn` has no facts column.
    - Session open, replace, append, end and expiry with an injected clock. A reply target stays `ENDED` after the session ends, and the ID is purged after 30 days. Startup purge removes expired text.
    - `set_setting` and `get_setting` round trip. Changing the setting does not touch `active_quiz`.
    - _Requirements: 2.6, 3.6, 4.5, 4.6, 9.8, 13.3_
  - [x] 3.4 Write property test for stored turns
    - **Property 2: Stored turns are the newest turns, truncated, in a single session**
    - Test `test_stored_turns_are_newest_truncated_single_session` in `tests/test_properties_followup.py`.
    - **Validates: Requirements 1.2, 3.5, 4.1, 4.3, 15.1**
  - [x] 3.5 Write property test for expiry
    - **Property 3: Expiry follows the idle limit and removes the text**
    - Test `test_expiry_follows_idle_limit_and_deletes_text` in `tests/test_properties_followup.py`.
    - **Validates: Requirements 4.4, 4.5**
  - [x] 3.6 Write property test for scoped history reset
    - **Property 11: Resetting history touches only the pool**
    - Test `test_scoped_history_reset` in `tests/test_properties_courses.py`.
    - **Validates: Requirements 10.2**

- [x] 4. Refactor `/ask` so follow-up can reuse it
  - [x] 4.1 Split `answer_question` and open a session after a successful answer
    - Add `Retrieval`, `AskResult`, `retrieve`, `generate_answer` (history as alternating user/assistant messages, optional standalone query) and `run_ask`. Keep `answer_question` as a thin wrapper that returns `run_ask(...).reply`.
    - `ask_command` collects the `message_id` of every sent chunk. When `ok` is true and at least one chunk was sent, it calls `store.open_ask_session(...)` with the explicit bank from the command and `settings.followup_max_turns`. Notice replies never touch the session.
    - Keep the `/ask` prompt free of any earlier turn.
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 3.3, 3.4_
  - [x] 4.2 Write unit tests for the refactor
    - All existing `/ask` tests still pass unchanged.
    - A successful answer opens a session with the right IDs. Each notice outcome (usage, bank not allowed, no results, Hindsight down, AI down) leaves an existing session untouched. A new answer replaces the old session. The `/ask` prompt contains no stored turn. An explicit bank is stored in the session.
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 5.3_

- [x] 5. Follow-up chat handlers
  - [x] 5.1 Implement `app/memory/followup.py`
    - `FollowupReplyFilter`: non-command text that replies to a known answer message, whatever its state.
    - `rewrite_query`: one Router call (temperature 0, max 120 tokens) that gets the window as JSON data, with a system prompt that says not to answer and to treat the data as data. Any failure returns the raw message.
    - `followup_reply_handler`: `ENDED` gives `FOLLOWUP_ENDED` with no capture and no Router call. Otherwise rewrite, `retrieve` (honoring the session bank), `generate_answer` with the window, send HTML chunks, then `append_turn`. Failures reuse the `/ask` notices and leave the session untouched.
    - `selesai_command`: end the session or reply `FOLLOWUP_NONE`.
    - Never log question or answer text. Never write to `notes/` or `captured_messages`.
    - _Requirements: 2.1, 2.3, 3.1, 3.3, 3.4, 3.5, 3.7, 3.8, 4.8, 5.1, 5.2, 6.2, 6.5_
  - [x] 5.2 Write unit tests for the follow-up flow
    - Fake reader, router and bot. Rewrite output is used for recall, the window reaches the answer call, a fixed bank stays fixed, a new turn is stored and extends the window.
    - Reply to an ended answer sends the ended notice with no Router call and no capture. No facts, Hindsight down and AI down leave the session unchanged. A failed rewrite falls back to the raw message.
    - `/selesai` with and without a session. `caplog` shows no question or answer text. No file or `captured_messages` row is created. An unexpected error replies with the internal-error text and keeps the session.
    - _Requirements: 1.5, 2.3, 3.1, 3.3, 3.4, 3.7, 3.8, 4.8, 5.1, 5.2, 6.2, 6.5_

- [x] 6. Checkpoint: follow-up chat
  - Run the full test suite. Ensure all tests pass, and ask the user if questions arise.

- [x] 7. Course discovery
  - [x] 7.1 Implement the pure parts of `app/study/courses.py`
    - `Scope` (`all` or `matkul`) with `label`, JSON helpers `get_scope` and `set_scope` on top of `store.get_setting` and `store.set_setting`.
    - `matkul_of`, `in_matkul` (whole path segments, optional `drive:` prefix), `sort_courses` (case-insensitive, distinct), `page_of` (page size 8, clamped), `course_token` (first 8 hex chars of sha1), `encode_cb`, `parse_cb` and `resolve_token` (returns `None` when the token is absent or ambiguous).
    - _Requirements: 7.2, 7.3, 7.4, 8.3, 8.6, 13.1, 13.2_
  - [x] 7.2 Implement the course scan
    - Add `list_course_folders(path)` to `app/monitor/bridge.py` using `open_readonly`: `SELECT rel_path, status FROM files WHERE bank_id = 'courses' AND status != 'deleting'`, grouped with `matkul_of`, counting files and synced files. It never raises and returns an error field when unreadable.
    - Add `load_course_list(settings, reader)`: run the scan in a thread; if unreadable, derive courses from Hindsight `document_id` values and mark the list incomplete; if both fail, return an empty list with a flag. No caching.
    - Never send the list or `bridge.db` content to the Router.
    - _Requirements: 7.1, 7.5, 7.6, 15.5_
  - [x] 7.3 Write unit tests for course discovery
    - Fixture `bridge.db` with the real `files` schema: several folders, `deleting` rows excluded, root-level files excluded, `pending` rows counted. Unreadable file falls back to Hindsight IDs with the incomplete flag. Both sources failing gives an empty list with the flag. Two reads after changing the fixture show no caching.
    - _Requirements: 7.1, 7.5, 7.6, 15.5_
  - [x] 7.4 Write property test for course name derivation
    - **Property 6: The course name comes from the path**
    - Test `test_matkul_from_path` in `tests/test_properties_courses.py`.
    - **Validates: Requirements 7.2, 7.3**
  - [x] 7.5 Write property test for course ordering
    - **Property 7: Course ordering is stable and case-insensitive**
    - Test `test_sort_courses_stable` in `tests/test_properties_courses.py`.
    - **Validates: Requirements 7.4**
  - [x] 7.6 Write property test for pagination
    - **Property 8: Pagination covers every item exactly once**
    - Test `test_pagination_covers_all_items` in `tests/test_properties_courses.py`.
    - **Validates: Requirements 8.3**
  - [x] 7.7 Write property test for callback data
    - **Property 9: Callback data is small, reversible and stable under list changes**
    - Test `test_callback_data_roundtrip_and_stability` in `tests/test_properties_courses.py`.
    - **Validates: Requirements 8.6**
  - [x] 7.8 Write property test for scope persistence
    - **Property 12: The active scope survives a restart**
    - Test `test_scope_survives_restart` in `tests/test_properties_courses.py`, using a file-backed store that is closed and reopened.
    - **Validates: Requirements 13.1, 13.2**

- [x] 8. Scoped study generation
  - [x] 8.1 Scope `select_concepts`, `send_study` and the renderers
    - `select_concepts(..., scope: Scope | None = None)`: filter the pool with `in_matkul`, intersect used IDs with the pool, and when the pool runs low call `reset_study_history_for` with the pool's IDs only. Semua Matkul keeps the bank-wide reset. Raise `MAX_POOL` to 3000.
    - `send_study(..., scope: Scope | None = None)` passes `scope.label` to the renderers. `render_quiz` and `render_refresher` accept `scope_label` and prepend `STUDY_SCOPE_LINE` when given. Defaults keep current behavior and tests.
    - Only pool facts reach the Router, and used facts are recorded after sending.
    - _Requirements: 9.4, 9.5, 9.6, 9.7, 10.1, 10.2, 10.3_
  - [x] 8.2 Write unit tests for scoped generation
    - Existing study tests pass unchanged. A matkul scope never yields facts from another folder, including `datamining` versus `datamining2`. History of other courses survives a reset. The header shows the scope label for a quiz and a refresher. Usage is recorded.
    - _Requirements: 9.4, 9.6, 9.7, 10.1, 10.2, 10.3_
  - [x] 8.3 Write property test for the scoped pool
    - **Property 10: The study pool is exactly the chosen course**
    - Test `test_scoped_pool_and_selection` in `tests/test_properties_courses.py`.
    - **Validates: Requirements 9.4, 9.5, 9.6, 10.1**
  - [x] 8.4 Write property test for the scope label
    - **Property 13: Every study message names its scope**
    - Test `test_render_contains_scope_label` in `tests/test_properties_courses.py`.
    - **Validates: Requirements 9.7**

- [x] 9. Picker UI and quiz flows
  - [x] 9.1 Implement the Matkul Picker
    - `build_picker(course_list, page, active, purpose)`: Semua Matkul first, courses two per row, check mark on the active scope, Previous and Next only where they apply, page number in the text, `MATKUL_LIST_INCOMPLETE` or `MATKUL_LIST_UNREADABLE` notes when needed.
    - `matkul_command` sends the picker (purpose `s`). `matkul_callback` handles `^mk:`: always `query.answer()` first; paging edits the same message; a stale or ambiguous token answers with `MATKUL_STALE` and rebuilds the picker; ignore "message is not modified".
    - Purpose `s`: store the scope and edit to `MATKUL_ACTIVE_SET`. Purposes `q` and `r`: edit to `MATKUL_WORKING` (removing the keyboard), call `send_study(scope=...)`, then store the scope on `sent` or `ai_unavailable`; on `no_material` show `STUDY_MATKUL_EMPTY` (plus `STUDY_MATKUL_PENDING` when `bridge.db` has files for it) with the picker again and the scope unchanged; on `hindsight_error` show the existing notice without a picker.
    - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 8.6, 8.7, 9.3, 11.1, 11.2, 11.3, 11.4_
  - [x] 9.2 Make `/quiz` and `/refresher` scope-aware
    - With an Active Matkul, call `send_study(scope=...)` without a picker. Without one, show the picker with purpose `q` or `r`.
    - On `no_material` for a matkul, reply with `STUDY_MATKUL_EMPTY` (and the pending wording when applicable) and show the picker. Hindsight or AI failures reply with the existing notices and no picker. A waiting quiz and the Active Matkul stay unchanged in the empty case.
    - _Requirements: 9.1, 9.2, 9.8, 11.1, 11.2, 11.3, 11.4_
  - [x] 9.3 Make the scheduled refresher follow the Active Matkul
    - Use the Active Matkul. If the status is `no_material`, retry once with Semua Matkul. With no Active Matkul use Semua Matkul. Never show the picker. A failure is logged and skipped as before.
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 12.5_
  - [x] 9.4 Write unit tests for the picker
    - Keyboards for 0, 1, 8, 9 and 17 courses, with the Previous and Next rules. Check mark on the active scope. Paging edits the same message. Stale token, ambiguous token and "message is not modified". Every tap answers the callback query, including ignored ones. Purpose `s` sets the scope without sending a quiz. Purposes `q` and `r` send the right content and set the scope after success, and leave it unchanged on `no_material`. Callback data stays within 64 bytes.
    - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 8.6, 8.7, 9.3_
  - [x] 9.5 Write unit tests for quiz and scheduled flows
    - `/quiz` and `/refresher` with and without an Active Matkul. Empty matkul with and without pending files. Hindsight and AI failures show no picker. Changing the scope keeps a waiting quiz and its grading. Scheduled refresher uses the Active Matkul, falls back to Semua Matkul, shows no keyboard, and skips cleanly on failure. The Router never receives the course list or `bridge.db` rows.
    - _Requirements: 9.1, 9.2, 9.8, 11.1, 11.2, 11.3, 11.4, 12.1, 12.2, 12.3, 12.4, 12.5, 15.5_

- [x] 10. Wiring
  - [x] 10.1 Register handlers and startup purge
    - In `register_handlers`, add `matkul`, `selesai` and `CallbackQueryHandler(matkul_callback, pattern=r"^mk:")` before the quiz-reply handler, and the follow-up reply handler (`FollowupReplyFilter(store) & TEXT & ~COMMAND`) right after the quiz-reply handler and before capture.
    - Call `store.purge_ask_data(...)` in `post_init` with the configured idle time.
    - _Requirements: 4.6, 6.1, 14.1, 14.2_
  - [x] 10.2 Write integration tests for routing
    - Build the real application with a fake token and fake updates, and assert: a reply to the quiz message goes to grading; a reply to an active answer goes to follow-up; a reply to an ended answer gets the ended notice; a plain note and a reply to an unrelated bot message still go to capture; a command is never a follow-up; `/status`, `/last`, `/undo`, `/quiz`, `/jawab` and the **Hapus** button behave as before while a session is active; the gate drops a callback from another user. `/help` lists `/matkul` and `/selesai` and mentions replying.
    - _Requirements: 2.1, 2.2, 2.4, 2.5, 6.1, 6.4, 14.1, 14.2_

- [x] 11. Checkpoint: both features
  - Run the full test suite. Ensure all tests pass, and ask the user if questions arise.

- [x] 12. Documentation and final checks
  - [x] 12.1 Update the README
    - Document follow-up chat (reply to an answer, `/selesai`, idle expiry, `FOLLOWUP_*` variables) and the course picker (`/matkul`, how courses are discovered, that a new folder appears once it contains a file known to gerbang-drive, what the scheduled refresher does). State that plain text is still always a note.
    - _Requirements: 14.1, 14.2_
  - [x] 12.2 Final verification
    - Confirm `requirements.txt` is unchanged and only `requirements-dev.txt` gained `hypothesis`. Run the whole suite and fix any failure. Write the manual deployment checklist into the README: ask and reply twice, wait past the idle time and reply again, add a course folder with one file in FileBrowser and open `/matkul`, and check `docker stats` against the 150 MiB limit.
    - _Requirements: 15.2, 15.3_

## Notes

Conventions for every task:

- Python 3.12, type hints, small modules as laid out in `design.md`.
- All user-facing Telegram text lives in `app/texts.py`, in casual Indonesian, with times in WITA.
- Never log secrets, question text, answer text or folder content.
- Tasks marked `*` are optional property-based tests.
- Several tasks append to the same test file or to `app/texts.py`. Re-read the file and use targeted edits so parallel work does not overwrite each other.
- Do not change `gerbang-drive` and do not add a runtime dependency.

## Task Dependency Graph

Each wave depends only on tasks in earlier waves. Tasks in the same wave can run in parallel.

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1", "1.3", "2.1", "3.1"] },
    { "id": 1, "tasks": ["1.2", "2.2", "2.3", "2.4", "3.2", "3.6", "7.1"] },
    { "id": 2, "tasks": ["3.3", "3.4", "3.5", "4.1", "7.2", "7.4", "7.5", "7.6", "7.7", "7.8", "8.1"] },
    { "id": 3, "tasks": ["4.2", "5.1", "7.3", "8.2", "8.3", "8.4", "9.1", "9.3"] },
    { "id": 4, "tasks": ["5.2", "9.2", "9.4"] },
    { "id": 5, "tasks": ["6", "9.5", "10.1"] },
    { "id": 6, "tasks": ["10.2", "12.1"] },
    { "id": 7, "tasks": ["11"] },
    { "id": 8, "tasks": ["12.2"] }
  ]
}
```
