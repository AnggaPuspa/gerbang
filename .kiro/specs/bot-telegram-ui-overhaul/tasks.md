# Implementation Plan: Telegram UI/UX Overhaul

## Overview

Python 3.12 changes to the existing `gerbang-bot`. A thin UI layer in `app/ui/` is added, and existing handlers are changed to use it. Pure builders return a `Screen` (text plus keyboard rows) so tests need no Telegram. Requirement numbers refer to `requirements.md` and property numbers to `design.md` in this spec.

Notes for the implementer:

- Add no Python dependency. Raise only the lower bound of `python-telegram-bot` to `>=22.7,<23` (task 1.1). The installed version is 22.8.
- `InlineKeyboardButton.style` is set only inside `app/ui/kit.py`. Do not pass `style=` anywhere else.
- Never log message text, transcripts, answers, keys, tokens or Telegram file URLs. Log exception type names only. User-facing strings are Indonesian constants.
- Reactions, drafts and `setMyCommands` fail soft: catch, log the exception type, continue.
- New UI strings go in `app/ui/copy.py` (create it in task 1.2 and append with targeted edits; re-read before editing, other tasks append too). Do not edit `app/texts.py` except to change or remove strings this spec replaces.
- Several tasks append to shared test files. Re-read a file before editing it and use targeted edits. Prefer a new test file per task.
- When a change breaks an existing test on purpose (new `/help` text, unknown-command text, capture confirmation, `del:` button), update that test in the same task. Task 11.2 fixes only what remains.
- Write each property test with the comment `# Feature: telegram-ui-overhaul, Property N: <text>`, at least 100 examples, and close every `Store` in `try/finally`.
- Use only restricted text alphabets in generated text where a normalizer could strip characters, as the earlier specs learned.

## Tasks

- [x] 1. Foundations
  - [x] 1.1 Dependency and settings
    - Change `requirements.txt` to `python-telegram-bot>=22.7,<23`. Check `Dockerfile` and any other pin file for the same bound.
    - Add `ASK_STREAMING_ENABLED` (bool, default `true`) to `Settings` in `app/config.py` and to `.env.example` with a short comment. An invalid value raises `ConfigError(variable, problem)` without the value.
    - Add `tests/test_config_ui.py` covering default, true, false and an invalid value.
    - _Requirements: 10.5, 11.4_
  - [x] 1.2 Implement `app/ui/kit.py` and `app/ui/copy.py`
    - Create the `app/ui/` package. Implement `btn`, `copy_btn`, `rows`, `markup`, `nv`, `parse_nv` and the style constants as in `design.md`. Enforce the layout rules (3 per row, label 20 or 24 alone, ASCII callback up to 64 bytes, one `primary` per keyboard) by raising `ValueError`.
    - Create `app/ui/copy.py` with the shared constants: button labels (`Â« Kembali`, `ðŸ  Menu`, `ðŸ”„ Refresh`), the `STALE_BUTTON` and `PROMPT_EXPIRED` notices.
    - _Requirements: 11.1, 11.2, 13.2, 13.6_
  - [x] 1.3 Write property test for keyboard layout rules
    - **Property 2: Keyboards obey the layout rules**
    - Test in `tests/test_ui_kit.py` with a strategy of random labels, callback data and styles. Add a helper `assert_keyboard_ok(markup)` in `tests/conftest.py` that later tasks reuse on every keyboard they build.
    - **Validates: Requirements 11.2, 13.2, 13.6**
  - [x] 1.4 Implement `app/ui/nav.py`
    - `Screen`, `UiContext`, the `SCREENS` registry and `screen` decorator, `edit_screen`, `send_screen` and `nv_callback` as in `design.md`. `nv_callback` answers the query once, handles unknown keys and builder errors with a toast, and never raises.
    - `edit_screen` ignores "message is not modified", falls back to a new message when the old one is gone, and falls back to plain text when HTML is rejected.
    - Add `tests/test_ui_nav.py` with example tests for each error path.
    - _Requirements: 13.1, 13.4_
  - [x] 1.5 Implement UI prompts and Quiet_Mode helpers
    - Add `Store.delete_setting(key)` and `Store.settings_with_prefix(prefix)` to `app/store.py`. No schema change.
    - Create `app/ui/prompts.py`: `put_prompt(store, message_id, kind, ref, now)`, `get_prompt(store, message_id, now) -> (prompt, expired) | None`, `delete_prompt`, `purge_prompts(store, now)` (24 hours), `ask_for_input(bot, chat_id, text, kind, ref, placeholder)` which sends a `ForceReply` and stores the prompt, a handler registry `register_prompt_handler(kind, fn)`, and `ui_input_handler(update, context)` which rejects an expired prompt with the `PROMPT_EXPIRED` notice, deletes the key and calls the registered handler. Add `is_quiet(store)` and `set_quiet(store, on)`.
    - Call `purge_prompts` from the existing housekeeping in `app/routines/engine.py` next to the other purges.
    - Add `tests/test_ui_prompts_store.py` with example tests for lifetime (15 minutes valid, kept 24 hours) and the helpers.
    - _Requirements: 12.1, 14.4, 14.5_
  - [x] 1.6 Route replies to UI prompts
    - In `app/routing.py` add `ReplyTarget.UI_PROMPT` and `Route.UI_INPUT`, evaluated for non-command TEXT right after `EDIT_PROMPT`.
    - In `app/dispatch.py` extend `build_facts` to look up the prompt after the quiz and routine prompt lookups (errors fall back to `OTHER`), and hand `UI_INPUT` to `ui_input_handler`.
    - Update the reference implementation and strategies in `tests/test_routing.py` and the dispatch tests so the existing exhaustive property covers the new value.
    - _Requirements: 2.5, 14.5_
  - [x] 1.7 Write property tests for prompts and routing
    - **Property 3: Routing stays total and deterministic with UI prompts**
    - **Property 4: A reply to a known UI prompt is never captured**
    - Property 3 extends `tests/test_routing.py`. Property 4 goes in `tests/test_ui_prompts.py` and drives `dispatch` with fake updates for valid and expired prompts.
    - **Validates: Requirements 2.5, 14.5**

- [x] 2. Home card and command menu (Phase 1)
  - [x] 2.1 Implement `app/ui/home.py`
    - `MENU_COMMANDS` (6 commands in the specified order, Indonesian descriptions), `register_bot_commands(application)`, the Home_Card Screen (`nv:h`), the all-commands Screen (`nv:c`), the 5 recent notes Screen (`nv:l`, same data as `/last`, edit in place), the ask prompt (`nv:q`, `ask_for_input` kind `ask`, handler runs the same code as `/ask <question>`), `/start`, `/menu`, `/help` handlers and `unknown_command` pointing to `/menu`.
    - Register screens through the `screen` decorator and the prompt handler through `register_prompt_handler`.
    - Remove `HELP_TEXT` and `UNKNOWN_COMMAND` from `app/texts.py` only if nothing else imports them after this task; otherwise leave them.
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 2.1, 2.2, 2.3, 2.4, 2.5_
  - [x] 2.2 Write property test for the command menu and the Home_Card
    - **Property 1: Menu commands are valid**
    - Test in `tests/test_ui_home.py`. Add example tests for the Home_Card grid, `/start`, `/menu`, `/help` all giving the same card, the unknown-command text of at most 2 lines, `register_bot_commands` failing soft, and that the removed commands are still registered in `main.register_handlers`.
    - **Validates: Requirements 1.1, 1.2, 1.3, 1.4, 2.1, 2.4**

- [x] 3. Capture confirmation (Phase 1)
  - [x] 3.1 Implement `app/ui/capture_ui.py` and the delete flow
    - Confirmation text and markup as in `design.md`. Change `render_outcome` in `app/capture/handlers.py` to use them. Media and link confirmations add the collapsed expandable preview, text and forward do not.
    - Add `del:` (ask), `dy:` (yes), `dn:` (cancel), `un:` (undo, only the latest capture) and `ls:` (new message with the 5 latest) callbacks in `app/capture/delete.py`. Keep `DELETE_CALLBACK_PATTERN` working for `del:`.
    - Add `react(bot, chat_id, message_id, emoji)` that never raises, and call it with `âœ` after a saved outcome in `deliver_outcome`.
    - Keep `Hapus` on the retry and already-saved paths consistent with the new flow.
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7_
  - [x] 3.2 Write property tests for confirmation and deletion
    - **Property 5: Confirmation shape**
    - **Property 6: Deletion needs confirmation**
    - **Property 7: Reaction failures are isolated**
    - Tests in `tests/test_ui_capture.py`. Update `tests/test_notes.py` Property 17 tests and `tests/test_capture_flows.py` for the new confirmation text.
    - **Validates: Requirements 3.1, 3.3, 3.4, 3.5, 3.7**

- [x] 4. Structured `/ask` answer (Phase 1)
  - [x] 4.1 Implement the sources quote, answer buttons and bank picker
    - Add `format_sources_quote(banks)` to `app/telegram_format.py` (one `<blockquote expandable>`, title plus one bank per line, HTML-escaped) and use it in `render_ask_html`. Keep `format_source_footer` for routines.
    - Verify `split_telegram_html`, `_walk_tags` and `_best_html_cut` handle `<blockquote expandable>` (attributes) and keep it balanced across chunks. Fix them if not.
    - Create `app/ui/ask_ui.py` with the answer keyboard (`ðŸ’¬ Lanjut` primary, `ðŸ—‚ Ganti Bank`, `ðŸ“ Simpan jadi Catatan` alone, `âœ… Selesai`, `ðŸ“‹ Salin Ringkas`), the continue prompt (`aq:c`, kind `followup`, handled by `followup_handler`), the bank picker (`aq:b`, `aq:s:<sid8>:<tok>`) and `Store.set_session_bank`.
    - Replace `answer_markup` in `app/memory/session_ui.py` with the new keyboard and extend `session_callback` for `c`, `b` and `s`, keeping `e`, `n` and `f` unchanged. A stale session prefix shows `SESSION_BUTTON_STALE` and changes nothing.
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6_
  - [x] 4.2 Write property tests for the answer structure
    - **Property 8: Sources quote stays balanced**
    - **Property 13: Stale buttons change nothing** (answer buttons part)
    - Tests in `tests/test_ui_ask.py`. Update `tests/test_ask_flow_routing.py` and `tests/test_session_logic.py` where the keyboard changed.
    - **Validates: Requirements 4.1, 4.4, 4.6, 13.4**

- [x] 5. LMS hub and notice buttons (Phase 1 and 2)
  - [x] 5.1 Implement `app/ui/lms_hub.py`
    - Hub, `Tugas`, `Jadwal` with `Hari ini`, `Besok`, `Minggu`, `Materi` with the `ðŸ”Ž Cari` prompt (kind `lms_search`), sync now (behind an `asyncio.Lock` in `bot_data`), snooze menu (3, 8, 24 hours) and resume, with the empty states of Requirement 6.3. Reuse `views.format_*` so data matches the commands, HTML-escaped.
    - Change `/lms`, `/tugas`, `/jadwal [arg]`, `/materi [query]` in `app/lms/commands.py` to open the matching Screen while keeping every argument form (`/lms sync`, `/lms jeda [jam]`, `/lms lanjut`) and the `LMS_DISABLED` reply.
    - _Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6_
  - [x] 5.2 Add buttons to LMS notices
    - Change `Send` in `app/lms/notify.py` and `app/lms/sync.py` to carry an optional markup, and update `_setup_lms` in `app/main.py` (only the `send` function) to pass `reply_markup` and `parse_mode`. Only `format_notice` messages get `[ðŸ“ Lihat Tugas][ðŸ”• Jeda 3 Jam]`; keepalive and token alerts do not.
    - Implement the `ln:t` and `ln:z3` callbacks in `app/ui/lms_hub.py` as in `design.md`.
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5_
  - [x] 5.3 Write tests for the LMS hub and notices
    - **Property 9: Notices carry the buttons, alerts do not**
    - **Property 10: No hub screen is empty**
    - Tests in `tests/test_ui_lms.py`. Keep `tests/test_lms_commands.py` and `tests/test_lms_notify_sync.py` green, updating only what the new Screens changed on purpose.
    - **Validates: Requirements 5.1, 5.4, 6.3**

- [x] 6. Study hub (Phase 2)
  - [x] 6.1 Implement `app/ui/study_hub.py`
    - Hub `nv:st` with scope, `ðŸ“– Refresher`, `â“ Kuis`, `ðŸŽ“ Pilih Matkul` using the existing `mk:` picker with a return to the hub. Attach `[âž¡ï¸ Kuis Lagi][ðŸŽ“ Ganti Matkul]` and `[ðŸ‘ Lihat Jawaban]` (`sq:n`, `sq:m`, `sq:a`) to the quiz message in `send_study`. `sq:a` replies with the escaped expected answer and does not mark the quiz answered.
    - Keep `/refresher`, `/quiz` and `/jawab` unchanged in behavior.
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5_
  - [x] 6.2 Write tests for the study hub
    - Example tests in `tests/test_ui_study.py`: hub text and buttons, `sq:a` leaves the quiz unanswered, a stale `sq:` after a new quiz changes nothing (Property 13, quiz part). Keep `tests/test_study.py` green.
    - **Validates: Requirements 7.3, 7.4, 13.4**

- [x] 7. Status and Model screen (Phase 2)
  - [x] 7.1 Implement `app/ui/status_hub.py`
    - One Screen from `format_status` and `format_model_status`, with `ðŸ”„ Refresh`, the Quiet_Mode toggle button showing its state, and `Â« Kembali`. `/status` and `/model` open the same content. A failing check shows as unreadable.
    - _Requirements: 8.1, 8.2, 8.3, 8.4_
  - [x] 7.2 Write tests for the status screen
    - Example tests in `tests/test_ui_status.py`: content, refresh edits in place, toggle flips and persists the setting, commands still reply.
    - **Validates: Requirements 8.1, 8.2, 8.3, 12.1**

- [x] 8. Routine improvements (Phase 2)
  - [x] 8.1 Status labels and `âž• Baru`
    - In `app/routines/ui.py` prefix list buttons with `ðŸŸ¢`, `â¸ï¸` or `âœ…`, cut to 20 characters, and add `âž• Baru` (`rt:new`). In `app/routines/handlers.py` handle `rt:new` by `ask_for_input` (kind `routine_new`) and register a prompt handler that runs the same draft flow as `/routine baru <text>`.
    - Update `tests/test_routine_ui.py` and `tests/test_routine_handlers.py` where labels changed.
    - _Requirements: 9.1, 9.2, 9.3_
  - [x] 8.2 Write property test for routine list labels
    - **Property 14: Routine list labels**
    - Test in `tests/test_ui_routines.py`.
    - **Validates: Requirements 9.1**

- [x] 9. Phase 3: streaming, quiet mode, button hierarchy
  - [x] 9.1 Implement streaming
    - Add `OpenRouterRouter.chat_stream` (SSE with `httpx`, same keys, cooldowns and model fallback as `chat`, falling back to `chat` on any failure) in `app/ai/openrouter.py`.
    - Create `app/ui/streaming.py` (`DraftStreamer`) as in `design.md`, using `bot.send_message_draft`.
    - Hook it into `ask_command` and `followup_handler` in `app/memory/ask.py` and `app/memory/followup.py`: placeholder, then `ðŸ”Ž Mencari di memoriâ€¦`, then `âœï¸ Menyusun jawabanâ€¦`, then deltas. Skip it when `ASK_STREAMING_ENABLED` is false. The final answer path stays exactly as before.
    - _Requirements: 10.1, 10.2, 10.3, 10.4, 10.5_
  - [x] 9.2 Write property test for streaming
    - **Property 11: Streaming is throttled and soft**
    - Test in `tests/test_ui_streaming.py` with a fake clock, a fake bot and a fake router. Add router tests for `chat_stream` fallback in `tests/test_openrouter_capture.py` style with `httpx.MockTransport`.
    - **Validates: Requirements 10.2, 10.4**
  - [x] 9.3 Implement Quiet_Mode in the capture path
    - In `app/capture/handlers.py` (`start_capture`, `deliver_outcome`, `capture_text`) check `is_quiet`. A saved or already-saved outcome sends no reply, no progress message and no buttons, only the reaction (`ðŸ‘€` while a media job runs, `âœ` when saved). Failures reply as before with the retry button.
    - _Requirements: 3.8, 12.2, 12.3, 12.4_
  - [x] 9.4 Write property test for Quiet_Mode
    - **Property 12: Quiet_Mode**
    - Test in `tests/test_ui_quiet.py` using the capture harness with fakes.
    - **Validates: Requirements 12.2, 12.3**
  - [x] 9.5 Audit button hierarchy and copy buttons
    - Make every keyboard use `kit.btn` and apply the color policy of `design.md` (no direct `InlineKeyboardButton(..., style=...)` outside `kit.py`). Cover `app/routines/ui.py`, `app/study/courses.py`, `app/memory/session_ui.py`, `app/capture/handlers.py`, `app/capture/delete.py`, `app/capture/retry.py` and the new hubs. Confirm the copy buttons of the confirmation and the answer.
    - Add `tests/test_ui_styles.py`: a source scan that fails if `style=` appears outside `app/ui/kit.py`, and Property 2 applied to a keyboard from every builder using `assert_keyboard_ok`.
    - **Validates: Requirements 11.1, 11.2, 11.3**

- [x] 10. Checkpoint: UI layer
  - Run the full test suite and make sure everything passes. Ask the user if questions arise.

- [x] 11. Wiring, documentation and superseded tests
  - [x] 11.1 Wire everything in `app/main.py`
    - Register `/menu`, `nv:`, `ln:`, `sq:`, `dy:`, `dn:`, `un:`, `ls:` handlers (callback handlers before the generic message handlers), keep all old commands, call `register_bot_commands` from `post_init` after the store is ready, and import the hub modules so their screens register. Keep `allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY]` (reactions and drafts need no extra update type).
    - _Requirements: 1.1, 1.4, 14.1, 14.3_
  - [x] 11.2 Update the superseded tests
    - Run the full suite, list the failures that come from deliberate changes (help text, unknown-command text, capture confirmation, `del:` flow, answer keyboard, routine labels) and update those tests to the new behavior. Do not weaken a test that guards unchanged behavior.
    - _Requirements: 14.1, 14.6_
  - [x] 11.3 Update README and `.env.example`
    - Document the new home, the 6 menu commands, the hubs, Quiet_Mode, streaming and `ASK_STREAMING_ENABLED`, the PTB bound, and the limits (no stop button, reaction list). Add a short manual checklist: menu shows 6 commands on a phone, `/menu` grid, edit in place feels right, reaction appears, streaming preview shows, colored buttons render, Quiet_Mode toggle.
    - _Requirements: 14.1_
  - [x] 11.4 Write integration tests for the full wiring
    - Build the real application with a fake token and feed real `Update` objects: `/menu` and every Home_Card button, a capture with Hapus confirm and Undo, `/ask` answer buttons including the bank picker, the LMS hub tabs and a notice button, the study hub, `âž• Baru`, Quiet_Mode on then a capture, and a non-allowlisted user being dropped.
    - Test in `tests/test_ui_integration.py`.
    - **Validates: Requirements 13.1, 14.3**

- [x] 12. Final checkpoint
  - Run the full test suite and make sure everything passes. List the manual phone checks from task 11.3 that remain. Ask the user if questions arise.

## Notes

- Checkpoints (tasks 10 and 12) have no sub-tasks and are run after the tasks before them.
- Manual checks that need a real phone and the real bot (menu rendering, button colors, streaming animation, reactions) are listed in task 11.3 and cannot be automated.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1", "1.2", "1.5"] },
    { "id": 1, "tasks": ["1.3", "1.4", "1.6"] },
    { "id": 2, "tasks": ["1.7", "2.1", "3.1", "4.1", "5.1"] },
    { "id": 3, "tasks": ["2.2", "3.2", "4.2", "5.2", "6.1"] },
    { "id": 4, "tasks": ["5.3", "6.2", "7.1", "8.1"] },
    { "id": 5, "tasks": ["7.2", "8.2", "9.1", "9.3"] },
    { "id": 6, "tasks": ["9.2", "9.4", "9.5"] },
    { "id": 7, "tasks": ["10"] },
    { "id": 8, "tasks": ["11.1"] },
    { "id": 9, "tasks": ["11.2", "11.3", "11.4"] },
    { "id": 10, "tasks": ["12"] }
  ]
}
```
