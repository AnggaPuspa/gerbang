# Requirements Document

## Introduction

This spec reworks the Telegram UI/UX of `Recall` (`gerbang-bot`) for the user's single-user bot. Today `/help` is one long wall of text, about 16 slash commands are listed in it, and the LMS and study features need typed parameters. The goal is a button-first experience on a phone that is quick to scan and does not pile up chat history, while every old slash command keeps working and the VPS (1.9 GiB RAM, container limit 150 MB) gets no new service.

It builds on the code now on `main` (after PR #6): the routing in `app/routing.py` and `app/dispatch.py`, the capture front end in `app/capture/`, the routines UI in `app/routines/`, the LMS module in `app/lms/` and the study module in `app/study/`.

The work has three phases. Phase 1 is the menu foundation and quick wins, Phase 2 is interactive hubs that edit one message in place, Phase 3 is polish with newer Bot API features.

### Research findings that shape the requirements

Checked on 2026-12-23 against `core.telegram.org/bots/api`, `core.telegram.org/bots/api-changelog`, `core.telegram.org/bots/guidelines`, `core.telegram.org/bots/features` and the `python-telegram-bot` (PTB) changelog. The installed PTB is 22.8 (Bot API 10.0).

| Topic | Verified fact | Consequence |
|---|---|---|
| Command menu | `setMyCommands` takes at most 100 commands. A command is 1 to 32 characters of lowercase letters, digits and underscores. A description is 1 to 256 characters. Scopes and `language_code` are supported. The Bot API may deliver commands that were never registered, so the bot must check every command itself. | Register 6 commands. All other commands keep working because the handlers stay registered. |
| Guidelines | Telegram says bots overuse slash commands and recommends buttons for main flows, no commands with parameters, and editing the keyboard in place when the user navigates. Menus and settings belong on inline keyboards because they leave no trace in the chat. | Hubs edit one message. Commands with parameters stay only as shortcuts. |
| Button colors | `InlineKeyboardButton.style` (`primary` blue, `success` green, `danger` red) was added in Bot API 9.4 (2026-02-09). PTB supports it from 22.7. Older clients show unstyled buttons. | Raise the PTB lower bound to `>=22.7`. Older clients need no fallback code. |
| Copy button | `CopyTextButton` exists since PTB 21.7. The text limit is `InlineKeyboardButtonLimit.MAX_COPY_TEXT`. | Copy buttons only carry text that fits the limit. |
| Expandable quote | HTML `<blockquote expandable>` is supported (PTB constant since 21.3). Quote entities cannot be nested. | Source lists use one expandable quote and never nest it. |
| Reactions | `setMessageReaction` lets a non-premium bot set at most one reaction per message, and only from a fixed list. `📝` is not in the list. `✍`, `👌`, `👍` and `👀` are. | Use `✍` for a saved note and `👀` for work in progress. A failed reaction never fails a capture. |
| Streaming | `sendMessageDraft` came in Bot API 9.3 and is open to all bots since 9.5. A draft is private-chat only, ephemeral (about 30 seconds) and must be followed by `sendMessage` with the final text. An empty text shows a "Thinking..." placeholder (Bot API 10.0). PTB 22.8 has `Bot.send_message_draft`. | Streaming drafts work for this single-user private chat. |
| Stop button | `can_stop` and `keep_on_stop` for drafts, and the `stopped_message_generation` update, came in Bot API 10.3 (2026-08-24). PTB 22.8 supports Bot API 10.0 only and has neither. | A stop button is not buildable on the installed library. It is out of scope until PTB supports Bot API 10.3 (PRD wording: "jika didukung versi library"). |

## Glossary

- **Home_Card**: the interactive home message with a 2-column button grid.
- **Hub**: one message that shows a summary and changes its own text and buttons when a button is tapped (edit in place).
- **Screen**: one state of a Hub, made of text plus a keyboard.
- **UI_Prompt**: a `ForceReply` message that asks the user for text, remembered so the reply is routed to the right handler.
- **Quiet_Mode**: a setting under which a saved note is acknowledged only by a reaction.
- **Draft_Stream**: a `sendMessageDraft` preview of an `/ask` answer while it is being generated.

## Requirements

### Requirement 1: Compact native command menu (Phase 1)

**User Story:** As the user, I want the `/` menu to show only the commands I use daily, so that I can find them at a glance.

#### Acceptance Criteria

1. WHEN the bot starts, THE Bot SHALL register exactly 6 commands with Telegram, in Indonesian, in this order: `/menu`, `/ask`, `/catat`, `/tugas`, `/routine`, `/help`.
2. THE descriptions SHALL be 1 to 256 characters and the command names SHALL be 1 to 32 lowercase characters.
3. IF registering the commands fails, THEN THE Bot SHALL log one warning without secrets and continue starting.
4. THE commands `/start`, `/last`, `/undo`, `/jadwal`, `/materi`, `/lms`, `/matkul`, `/refresher`, `/quiz`, `/jawab`, `/status`, `/model` and `/selesai` SHALL keep working with the same arguments and results as before, and SHALL NOT appear in the menu.

### Requirement 2: Interactive Home_Card (Phase 1)

**User Story:** As the user, I want one tidy home screen, so that I can reach any feature with a tap.

#### Acceptance Criteria

1. WHEN The user sends `/start`, `/menu` or `/help`, THE Bot SHALL reply with one Home_Card: a bold title, a one-line description and a 2-column grid: `💬 Tanya Memori` and `📝 5 Catatan Terakhir`; `🎓 Kuliah / LMS` and `⏰ Rutinitas`; `📚 Belajar` and `⚙️ Status & Model`.
2. THE Home_Card MAY have one extra full-width row `📖 Semua Perintah` that edits the message into the list of every command, with `« Kembali`.
3. WHEN Budi taps a Home_Card button, THE Bot SHALL edit that same message into the matching Screen, and each Screen SHALL offer a way back to the Home_Card.
4. WHEN The user sends an unknown command, THE Bot SHALL reply in at most 2 lines that point to `/menu`, and SHALL NOT list commands.
5. THE `💬 Tanya Memori` button SHALL open a UI_Prompt asking for the question, and the reply SHALL be handled like `/ask <question>`.

### Requirement 3: Cleaner capture confirmation (Phase 1)

**User Story:** As the user, I want a short confirmation with the right actions, so that capturing stays fast.

#### Acceptance Criteria

1. WHEN a text, forward, voice note, link or photo is saved, THE Bot SHALL reply with a confirmation whose first line is one line: an icon, the word saved and the file name in monospace.
2. WHERE the capture is a voice note, link or photo, THE confirmation MAY add one collapsed expandable quote with a short preview of the derived text. Text and forward captures SHALL have the one line only.
3. THE confirmation SHALL carry buttons `↩️ Undo`, `📋 5 Terakhir` and `🗑 Hapus` in one row, and a second row with a copy button holding the note path (Requirement 11.3).
4. WHEN Budi taps `🗑 Hapus`, THE Bot SHALL ask for confirmation first, with the safe option `Batal` on the left and `Ya, hapus` on the right.
5. WHEN Budi taps `↩️ Undo` and the note is still the latest non-deleted capture, THE Bot SHALL delete it without a second confirmation and show that the save was undone. Otherwise THE Bot SHALL answer with a short notice and change nothing.
6. WHEN Budi taps `📋 5 Terakhir`, THE Bot SHALL send the list of the 5 latest notes as a new message and SHALL leave the confirmation unchanged.
7. WHEN a capture is saved, THE Bot SHALL react to the original message with `✍`. IF the reaction fails, THEN the capture result SHALL be unaffected and only the exception type SHALL be logged.
8. WHILE a media capture is processing and Quiet_Mode is on, THE Bot SHALL react with `👀` and replace it with `✍` when the note is saved.

### Requirement 4: Structured `/ask` answer (Phase 1)

**User Story:** As the user, I want the answer first and the sources tucked away, so that I do not scroll.

#### Acceptance Criteria

1. THE source list of an answer SHALL be one `<blockquote expandable>` with a title line and one bank per line, placed after the answer text, and SHALL never be nested in another quote.
2. THE last message of an answer SHALL carry the buttons `💬 Lanjut`, `🗂 Ganti Bank`, `📝 Simpan jadi Catatan` and `✅ Selesai`, with at most 2 buttons per row.
3. WHEN Budi taps `💬 Lanjut`, THE Bot SHALL open a UI_Prompt asking for the follow-up question, and the reply SHALL be handled as a follow-up in the current session.
4. WHEN Budi taps `🗂 Ganti Bank`, THE Bot SHALL edit the message into a picker with `🌐 Semua bank` and the available banks, then set the bank of the current session and confirm it. IF the session has expired, THEN THE Bot SHALL say so and change nothing.
5. `📝 Simpan jadi Catatan` and `✅ Selesai` SHALL behave as `Simpan sebagai Catatan` and `Akhiri Obrolan` do today, including that saving leaves `last_active_at` unchanged.
6. THE splitting of long answers SHALL keep tags and the expandable quote balanced in every chunk of at most 4096 characters.

### Requirement 5: Actions on LMS notifications (Phase 1)

**User Story:** As the user, I want to act on a deadline notice directly, so that I do not type a command.

#### Acceptance Criteria

1. THE new-assignment notice and each staged deadline reminder SHALL carry buttons `📝 Lihat Tugas` and `🔕 Jeda 3 Jam`.
2. WHEN Budi taps `📝 Lihat Tugas`, THE Bot SHALL edit that message into the pending assignments Screen with a way back.
3. WHEN Budi taps `🔕 Jeda 3 Jam`, THE Bot SHALL snooze LMS notices for 3 hours using the existing snooze state, show a short toast and replace the buttons with a notice of the resume time.
4. THE keepalive and token alerts SHALL NOT get these buttons.
5. THE delivery rules (claims, quiet hours, snooze, merge into one message) SHALL stay as they are.

### Requirement 6: LMS hub (Phase 2)

**User Story:** As the user, I want one LMS home with tabs, so that I never type `/jadwal hari ini`.

#### Acceptance Criteria

1. WHEN The user sends `/lms` with no argument or taps `🎓 Kuliah / LMS`, THE Bot SHALL show one Hub message with the last sync status, the number of pending assignments, active courses and materials, and these buttons: `📝 Tugas`, `📅 Jadwal`, `📚 Materi`, `🔄 Sync Sekarang`, `🔕 Jeda Notif`, `« Kembali`.
2. EACH tab SHALL edit the same message. `📅 Jadwal` SHALL offer `Hari ini`, `Besok` and `Minggu`. `📚 Materi` SHALL offer `🔎 Cari`, which opens a UI_Prompt for a keyword.
3. WHEN there is no schedule or no data yet, THE Bot SHALL show a friendly empty state with a `🔄 Sync` button instead of an empty screen.
4. `🔄 Sync Sekarang` SHALL run one sync, update the Hub with the result and keep it as a single message. A sync already running SHALL be answered with a toast and not started twice.
5. `🔕 Jeda Notif` SHALL offer 3 h, 8 h and 24 h, and `🔔 Lanjutkan` while a snooze is on.
6. THE commands `/tugas`, `/jadwal [arg]`, `/materi [query]` and `/lms [sync|jeda [jam]|lanjut]` SHALL keep their arguments and open the matching Screen, with the same data as before. The LMS-disabled message SHALL stay.

### Requirement 7: Study hub (Phase 2)

**User Story:** As the user, I want to pick a course and a study mode with buttons, so that quiz and refresher feel like one flow.

#### Acceptance Criteria

1. WHEN Budi taps `📚 Belajar`, THE Bot SHALL show a Hub with the current course scope and the buttons `📖 Refresher`, `❓ Kuis` and `🎓 Pilih Matkul`.
2. THE course choice SHALL reuse the existing picker (`mk:` callbacks) and return to the Study hub.
3. AFTER a quiz question is sent, THE Bot SHALL show `➡️ Kuis Lagi`, `🎓 Ganti Matkul` and `👁 Lihat Jawaban`.
4. `👁 Lihat Jawaban` SHALL show the stored expected answer for the active quiz and SHALL NOT mark the quiz answered. Free-text answers SHALL still go through a normal reply.
5. `/refresher`, `/quiz` and `/jawab` SHALL work as before.

### Requirement 8: Status and Model screen (Phase 2)

**User Story:** As the user, I want health and model info together.

#### Acceptance Criteria

1. WHEN Budi taps `⚙️ Status & Model`, THE Bot SHALL edit into one Screen with the content of `/status` and `/model` in a compact layout.
2. THE Screen SHALL offer `🔄 Refresh`, the Quiet_Mode toggle (Requirement 12) and `« Kembali`.
3. `/status` and `/model` SHALL keep working and open the same content.
4. Collecting status SHALL NOT block the bot: a failing check SHALL show as unreadable, as it does today.

### Requirement 9: Better `/routine` (Phase 2)

#### Acceptance Criteria

1. THE routine list buttons SHALL show the state: `🟢` for active, `⏸️` for paused and `✅` for done, followed by the routine name, in at most 20 characters.
2. THE list SHALL have a `➕ Baru` button that opens a UI_Prompt. THE reply SHALL be handled like `/routine baru <text>`.
3. `/routine` and `/routine baru <text>` SHALL keep working, and drafts, edits and runs SHALL behave as before.

### Requirement 10: Streaming `/ask` (Phase 3)

#### Acceptance Criteria

1. WHILE an `/ask` or follow-up answer is being produced, THE Bot SHALL show a Draft_Stream in the private chat: first the "Thinking..." placeholder, then a status line while memory is searched, then the growing answer text when the router can stream.
2. THE Draft_Stream SHALL be plain text without markup, SHALL be rate limited to at most one update per second and SHALL stop after the final message is sent.
3. THE final answer SHALL be sent with `sendMessage`, with formatting, sources and buttons, exactly as without streaming.
4. IF a draft call fails or the router cannot stream, THEN THE Bot SHALL give the answer without streaming and SHALL NOT report an error.
5. THE setting `ASK_STREAMING_ENABLED` (default true) SHALL turn it off.
6. A stop button is out of scope on the installed library (see the research table).

### Requirement 11: Button hierarchy and quick copy (Phase 3)

#### Acceptance Criteria

1. THE Bot SHALL use `primary` for the main action of a screen, `success` for positive or active actions and `danger` for delete or other destructive actions, through one helper that is the only place that sets `style`.
2. A screen SHALL have at most one `primary` button. Neutral buttons SHALL have no style.
3. THE confirmation of a note SHALL carry a copy button with the note path. THE answer message MAY carry a copy button with a summary of at most `MAX_COPY_TEXT` characters.
4. THE required PTB version SHALL be `>=22.7,<23`.

### Requirement 12: Quiet capture mode (Phase 3)

#### Acceptance Criteria

1. THE toggle SHALL live on the Status & Model screen and the choice SHALL be stored so it survives a restart. THE default SHALL be off.
2. WHILE Quiet_Mode is on, THE Bot SHALL acknowledge a saved note with a reaction only and SHALL NOT send a reply, a progress message or buttons.
3. WHILE Quiet_Mode is on, a failure SHALL still produce a reply, with the retry button where it applied before.
4. WHILE Quiet_Mode is on, `/undo` and `/last` SHALL still work.

### Requirement 13: Navigation and design rules

#### Acceptance Criteria

1. NAVIGATION between menus and tabs SHALL edit the same message. A Screen deeper than 2 levels SHALL have both `« Kembali` and `🏠 Menu`.
2. A keyboard row SHALL have at most 3 buttons, a label SHALL be about 20 characters at most, and emoji SHALL be used consistently per feature.
3. DELETE actions SHALL ask for confirmation with the safe option on the left, except `↩️ Undo` (Requirement 3.5).
4. EVERY button tap SHALL be answered with `answerCallbackQuery` at once, with a toast when feedback helps. A tap on an expired or stale button SHALL show a short notice and change nothing.
5. A Screen SHALL have at most 3 text zones: a bold title, a summary or quote, and an italic note. Long lists SHALL be inside an expandable quote. Paths and ids SHALL be monospace. User text SHALL be HTML-escaped.
6. `callback_data` SHALL be ASCII and at most 64 bytes.
7. THE Bot SHALL stay chat-native: no Mini App and no extra web server or process.

### Requirement 14: Compatibility, security and tests

#### Acceptance Criteria

1. EVERY existing command SHALL keep its behavior. Behavior that this spec replaces on purpose (the `/help` text, the unknown-command text, the capture confirmation text) SHALL be updated in the matching tests.
2. NO token, key or Telegram file URL SHALL appear in a message or a log. Logs SHALL hold exception type names only.
3. ONLY the allowed user SHALL reach any new handler. The existing gate covers messages and callback queries.
4. THE state added by this spec (Quiet_Mode, UI prompts) SHALL use the existing `bot_setting` table and SHALL NOT change the schema version.
5. A UI_Prompt SHALL be valid for 15 minutes. A reply after that SHALL get a short notice and SHALL NOT be saved as a note by mistake.
6. THE whole test suite SHALL pass. New logic with clear input and output SHALL have property tests with at least 100 examples.
7. MEMORY: no new background process, no new dependency and no unbounded in-memory state.
