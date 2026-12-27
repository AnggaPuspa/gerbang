# Design Document

## Overview

A thin UI layer, `app/ui/`, is added on top of the existing features. It does not change what the features do. It changes how they are shown and reached.

```
Telegram update
  -> gate (allowlist)                      app/security.py            (unchanged)
  -> CommandHandler(...)                   old commands, same args    (bodies now open Screens)
  -> CallbackQueryHandler(nv:/ln:/sq:/...) app/ui/*                   (new, edit in place)
  -> MessageHandler -> dispatch            app/dispatch.py            (new route UI_INPUT)
```

Principles:

- **Screens are data.** Each Hub builds `Screen(text, rows, parse_mode)`. Builders are pure functions of a small context (store, now, settings), so tests need no Telegram.
- **One edit helper.** `edit_screen` edits the message that held the tapped button, ignores "message is not modified" and falls back to a new message only when the old one is gone.
- **One button helper.** `kit.btn()` is the only place that sets `style`, so the color policy lives in one file.
- **No new state outside `bot_setting`.** UI prompts and Quiet_Mode use `bot_setting`. The schema version stays 3.
- **Every external call fails soft.** A reaction, a draft or `setMyCommands` that fails is logged by exception type and never changes the main result.

## Module map

| Module | New or changed | Role |
|---|---|---|
| `app/ui/kit.py` | new | `btn`, `copy_btn`, `rows`, `markup`, style constants, label and callback validation, `nv:` codec |
| `app/ui/nav.py` | new | `Screen`, `edit_screen`, `send_screen`, screen registry, `nv_callback` |
| `app/ui/prompts.py` | new | UI prompt registry in `bot_setting`, `ForceReply` helper, `ui_input_handler`, Quiet_Mode helpers |
| `app/ui/home.py` | new | Home_Card, all-commands screen, `/start /menu /help`, unknown command, `register_bot_commands` |
| `app/ui/capture_ui.py` | new | confirmation text and markup, delete confirmation, reaction helper |
| `app/ui/ask_ui.py` | new | answer keyboard, bank picker, continue prompt, sources quote |
| `app/ui/lms_hub.py` | new | LMS hub screens and callbacks, notice buttons |
| `app/ui/study_hub.py` | new | study hub and post-quiz buttons |
| `app/ui/status_hub.py` | new | status and model screen, Quiet_Mode toggle |
| `app/ui/streaming.py` | new | `DraftStreamer` |
| `app/ai/openrouter.py` | changed | `chat_stream` (SSE) with fallback to `chat` |
| `app/routing.py`, `app/dispatch.py` | changed | `ReplyTarget.UI_PROMPT`, `Route.UI_INPUT` |
| `app/capture/handlers.py`, `app/capture/delete.py` | changed | use `capture_ui`, delete flow |
| `app/memory/ask.py`, `followup.py`, `session_ui.py`, `app/telegram_format.py` | changed | answer structure, buttons, streaming hook |
| `app/lms/commands.py`, `notify.py`, `sync.py` | changed | commands open Screens, notices carry buttons |
| `app/study/refresher.py`, `courses.py` | changed | post-quiz buttons, return to hub |
| `app/routines/ui.py`, `handlers.py` | changed | status emoji labels, `➕ Baru` |
| `app/main.py` | changed | register handlers, `register_bot_commands` in `post_init` |
| `app/store.py` | changed (no schema change) | `delete_setting`, `settings_with_prefix`, `set_session_bank` |
| `app/config.py` | changed | `ASK_STREAMING_ENABLED` |
| `requirements.txt` | changed | `python-telegram-bot>=22.7,<23` |

## Components

### `kit.py`

```python
PRIMARY, SUCCESS, DANGER = "primary", "success", "danger"

def btn(text: str, data: str, *, style: str | None = None) -> InlineKeyboardButton
def copy_btn(text: str, copy: str) -> InlineKeyboardButton   # copy cut to MAX_COPY_TEXT
def rows(buttons: Sequence[InlineKeyboardButton], per_row: int = 2) -> list[list[...]]
def markup(rows) -> InlineKeyboardMarkup
def nv(*parts: str) -> str          # "nv:" + ":".join(parts), asserts ASCII and <= 64 bytes
def parse_nv(data: str) -> tuple[str, ...] | None
```

Rules enforced here and checked by property tests:

- a row has at most 3 buttons; `rows(..., per_row)` clamps `per_row` to 3
- a label is at most 20 characters, or at most 24 when it is alone in its row (for `📝 Simpan jadi Catatan`)
- `callback_data` is ASCII and 1 to 64 bytes
- `style` must be one of the three values; anything else raises `ValueError`
- a keyboard has at most one `primary` button (`markup` raises otherwise, so tests catch a violation)

Color policy: `primary` is the single main action of a screen (`💬 Lanjut`, `🔄 Sync Sekarang`, `➡️ Kuis Lagi`, `Simpan` on a draft). `success` marks an active or positive toggle (`🟢` routine in a detail card, `🔔 Lanjutkan`, `Ya, simpan`). `danger` marks delete (`🗑 Hapus`, `Ya, hapus`). Navigation buttons (`« Kembali`, `🏠 Menu`) have no style.

### `nav.py`

```python
@dataclass(frozen=True)
class Screen:
    text: str
    rows: list[list[InlineKeyboardButton]]
    parse_mode: str | None = "HTML"

ScreenBuilder = Callable[[UiContext, tuple[str, ...]], Awaitable[Screen]]
SCREENS: dict[str, ScreenBuilder]          # key = first segment after "nv:"
def screen(key: str): ...                  # decorator that registers a builder

async def edit_screen(query, screen) -> None
async def send_screen(message_or_bot, screen, **kw) -> Message
async def nv_callback(update, context) -> None
```

`UiContext` holds `bot_data`, `bot`, `now` (from the `Clock`), `chat_id`, and the tapped message. `nv_callback` calls `query.answer()` once, parses the data, looks up the builder, builds the Screen and calls `edit_screen`. An unknown key or a builder error answers with a short toast and changes nothing.

`edit_screen` calls `edit_message_text` with `link_preview_options` disabled. `BadRequest("message is not modified")` is ignored. `BadRequest` for a missing or too old message falls back to `send_screen`. HTML that Telegram rejects falls back to plain text, using the existing `telegram_html_to_plain`.

Depth rule: a builder returns `« Kembali` (its parent) and, when its depth is over 2, `🏠 Menu` (`nv:h`).

### Callback namespaces

| Prefix | Owner | Examples |
|---|---|---|
| `nv:` | hub navigation, edit in place | `nv:h` home, `nv:c` all commands, `nv:l` 5 last, `nv:q` ask prompt, `nv:lm` LMS hub, `nv:lm:t` tugas, `nv:lm:j:0/1/2` jadwal today/tomorrow/week, `nv:lm:m` materi, `nv:lm:ms` search prompt, `nv:lm:sy` sync, `nv:lm:z` snooze menu, `nv:lm:z:3/8/24`, `nv:lm:zc` resume, `nv:rt` routine list, `nv:st` study hub, `nv:sx` status |
| `ln:` | buttons on LMS notices | `ln:t` see tasks, `ln:z3` snooze 3 h |
| `del:` `dy:` `dn:` `un:` `ls:` | capture confirmation | `del:<mid>` ask confirm, `dy:<mid>` yes, `dn:<mid>` cancel, `un:<mid>` undo, `ls:` list 5 |
| `aq:` | answer buttons | existing `e`, `n`, plus `c` continue, `b` bank picker, `s:<sid8>:<tok>` set bank |
| `sq:` | after quiz | `sq:n` again, `sq:m` change course, `sq:a` show answer |
| `mk:` `rt:` `rd:` `cr:` | existing | unchanged, `rt:new` added for `➕ Baru` |

All data is ASCII and at most 64 bytes. A bank token is the first 8 hex characters of `sha1(bank_id)`, resolved against the discovered banks at tap time, `_` means all banks.

### UI prompts (`prompts.py`)

A UI prompt is a `ForceReply` message the bot sent. It is remembered in `bot_setting`:

- key `uip:<prompt_message_id>`, value JSON `{"k": kind, "r": ref, "t": created_ts}`
- kinds: `ask` (question for `/ask`), `followup` (ref = session id prefix), `routine_new`, `lms_search`
- valid for 15 minutes; the key is kept 24 hours so a late reply gets the expired notice instead of being captured as a note (Requirement 14.5). Housekeeping deletes keys older than 24 hours.

`Store` gets two small helpers (no schema change): `delete_setting(key)` and `settings_with_prefix(prefix) -> list[(key, value)]`.

Routing changes (pure, in `app/routing.py`):

- `ReplyTarget.UI_PROMPT` and `Route.UI_INPUT` are added.
- In `decide_route`, for TEXT that is not a command: quiz reply first, then `EDIT_PROMPT`, then **`UI_PROMPT -> UI_INPUT`**, then the answer rules. Everything else is unchanged.
- `build_facts` in `dispatch.py` looks up `uip:<reply_message_id>` after the quiz and routine prompt lookups. Any lookup error falls back to `OTHER`, as today.
- `dispatch` hands `UI_INPUT` to `ui_input_handler`, which reads the prompt, rejects an expired one with a short notice, deletes the key and calls the handler registered for its kind.

### Quiet_Mode

`bot_setting` key `ui_quiet_mode` = `"1"` or `"0"` (missing means off). `prompts.py` exposes `is_quiet(store)` and `set_quiet(store, on)`.

### Capture confirmation (`capture_ui.py`)

```
✅ Tersimpan · <code>2026-12-23-1802-tg1234.md</code>            (text, forward)
🎙 Voice tersimpan · <code>...md</code>
<blockquote expandable>cleaned excerpt, at most ~300 chars</blockquote>   (voice, link, photo only)
```

Keyboard: row 1 `↩️ Undo` `📋 5 Terakhir` `🗑 Hapus` (`danger` on Hapus), row 2 `📋 Salin Path` (`copy_btn` with the path).

Delete flow:

- `del:<mid>` -> edit the message to `Hapus catatan ini?` with `Batal` (left, `dn:<mid>`) and `Ya, hapus` (right, `dy:<mid>`, `danger`).
- `dy:<mid>` -> `delete_capture`, then the existing result texts.
- `dn:<mid>` -> restore the confirmation.
- `un:<mid>` -> allowed only when `store.latest_capture().tg_message_id == mid`, deletes with no second prompt and edits to a short "dibatalkan" text. Otherwise a toast says the note is no longer the latest.
- `ls:` -> send `format_last` as a new reply with its own `« ` free keyboard (the list), leaving the confirmation as it is.

Reaction: `react(bot, chat_id, message_id, emoji)` calls `set_message_reaction` with `ReactionTypeEmoji`. It never raises. `✍` for saved, `👀` for work in progress.

Quiet_Mode in the capture path: `deliver_outcome` and `start_capture` check `is_quiet`. On a saved or already-saved outcome there is no reply, no progress message and no buttons, only the reaction. On any failure or rejection the normal reply is sent.

### `/ask` answer (`ask_ui.py`, `telegram_format.py`)

Text: `markdown_to_telegram_html(body)`, then one `<blockquote expandable>` for sources:

```
<blockquote expandable><b>Sumber · 3 bank</b>
personal
courses
notes</blockquote>
```

`split_telegram_html` must treat `blockquote` with the `expandable` attribute like any tag: it is closed at a cut and reopened in the next chunk. A task verifies and fixes `_walk_tags` and `_best_html_cut` for attributes.

Keyboard on the last chunk:

```
[💬 Lanjut][🗂 Ganti Bank]
[📝 Simpan jadi Catatan]
[✅ Selesai][📋 Salin Ringkas]
```

- `aq:c:<sid8>` sends a `ForceReply` prompt (`followup`), the reply is handled by the existing `followup_handler`.
- `aq:b:<sid8>` edits the message into the bank picker built from `_discover_available`. A pick calls `Store.set_session_bank(session_id, bank_id | None)` and edits back to the answer keyboard with a toast. A stale session prefix shows `SESSION_BUTTON_STALE` and changes nothing.
- `aq:e` and `aq:n` keep their behavior. The `📋 Salin Ringkas` text is the first sentences of the plain answer, cut to `MAX_COPY_TEXT`.

### LMS hub (`lms_hub.py`)

Home of the hub (`nv:lm`):

```
<b>🎓 Kuliah / LMS</b>
Sync terakhir: 23 Des 17:15 WITA · ok
📝 3 tugas pending · 📚 5 matkul · 🗂 42 materi
<i>Notifikasi: aktif</i>                       (or "dijeda sampai ...")
[📝 Tugas][📅 Jadwal][📚 Materi]
[🔄 Sync Sekarang][🔕 Jeda Notif]
[« Kembali]
```

Screens reuse `views.format_tugas`, `format_jadwal`, `format_materi` (HTML-escaped) so the data is the same as the commands. Empty state: `Belum ada jadwal. Coba sync dulu.` plus `🔄 Sync`. `🔄 Sync Sekarang` runs `sync.run_once()` behind an `asyncio.Lock` held in `bot_data`; a second tap while it runs answers with a toast.

Notices: `notify.deliver` gets `markup` support. `Send` becomes `Callable[[str, InlineKeyboardMarkup | None], Awaitable]` and `main._setup_lms.send` passes `reply_markup` and `parse_mode`. Only `format_notice` messages get `[📝 Lihat Tugas][🔕 Jeda 3 Jam]`. `ln:t` edits the notice into the tugas Screen with `« Kembali` back to the hub. `ln:z3` stores `SNOOZE_KEY = now + 3 h`, answers a toast and edits the keyboard away, leaving `🔕 Jeda sampai HH:MM WITA` in the text.

### Study hub (`study_hub.py`)

`nv:st`: title, current scope (`get_scope(store)`), buttons `📖 Refresher`, `❓ Kuis`, `🎓 Pilih Matkul`. `Pilih Matkul` opens the existing picker with a return target of the study hub. After the quiz message, `send_study` attaches `[➡️ Kuis Lagi][🎓 Ganti Matkul]` and `[👁 Lihat Jawaban]`. `sq:a` replies with `ActiveQuiz.expected_answer` (HTML-escaped) as a new message and does not call `mark_quiz_answered`.

### Status and Model (`status_hub.py`)

One Screen from `format_status(collect_status(...))` plus `format_model_status(router.status())`, with `[🔄 Refresh]`, `[🔇 Mode Senyap: Mati]` (shows the state, `success` when on) and `[« Kembali]`. The status check keeps its per-check soft failure.

### Routines

`render_list` labels become `🟢 name`, `⏸️ name`, `✅ name` cut to 20 characters. A `➕ Baru` button (`rt:new`) sends a `ForceReply` UI prompt (`routine_new`). The reply goes to the existing draft flow used by `/routine baru`.

### Streaming (`streaming.py`)

```python
class DraftStreamer:
    def __init__(self, bot, chat_id, *, enabled, clock, min_interval=1.0): ...
    async def start(self)                  # empty-text draft: "Thinking..."
    async def status(self, text: str)      # "🔎 Mencari di memori..." then "✍️ Menyusun jawaban..."
    async def feed(self, delta: str)       # append, push at most once per min_interval
    async def reset(self)                  # router fell back: clear the buffer
    async def finish(self)                 # stop; nothing to clean up, the final sendMessage replaces the draft
```

- `draft_id` is a random non-zero integer per answer. Same `draft_id` between updates gives the animated preview.
- Plain text only, no `parse_mode`, cut to the last 4000 characters of the buffer.
- Any exception disables the streamer for that answer and logs the exception type once.
- The drafts exist only for the private chat of the allowed user (`chat_id` equals `allowed_user_id`).

Router: `OpenRouterRouter.chat_stream(messages, on_delta, *, models=None, timeout=None)` posts `stream: true`, reads SSE lines with `httpx` (`aiter_lines`), calls `on_delta` per content delta and returns the same result type as `chat`. It uses the same key order, cooldowns and model fallback. If anything fails before or during the stream, it returns `await self.chat(...)` and the caller calls `streamer.reset()`. If `ASK_STREAMING_ENABLED` is false or `Settings` says so, `ask_command` and `followup_handler` skip the streamer and call `chat` as today.

No stop button: PTB 22.8 has no `can_stop` and no `stopped_message_generation` update.

### Home and commands (`home.py`)

`MENU_COMMANDS` is a constant list of 6 `BotCommand`s. `register_bot_commands(application)` runs in `post_init` and calls `set_my_commands(MENU_COMMANDS)` (default scope, no `language_code`, so it covers every user). A failure logs one warning.

Home_Card text:

```
<b>🧠 Recall</b>
Second brain-mu: catat, tanya, belajar.
[💬 Tanya Memori][📝 5 Catatan Terakhir]
[🎓 Kuliah / LMS][⏰ Rutinitas]
[📚 Belajar][⚙️ Status & Model]
[📖 Semua Perintah]
```

`unknown_command` replies `Perintah nggak dikenal. Buka /menu ya.`

## Error handling

| Case | Behavior |
|---|---|
| Tap on a stale or expired button | toast with a short notice, message unchanged |
| `edit_message_text` says not modified | ignored |
| Message too old or deleted | new message |
| HTML rejected | plain text fallback |
| `set_message_reaction` fails | logged by type, ignored |
| `send_message_draft` fails | streamer disabled for that answer, answer sent normally |
| `chat_stream` fails | `chat` fallback, `streamer.reset()` |
| `set_my_commands` fails | one warning, startup continues |
| Late reply to a UI prompt | expired notice, not captured |
| LMS disabled | `LMS_DISABLED` text, hub unavailable |

## Correctness properties

Property tests use Hypothesis with at least 100 examples and carry `# Feature: telegram-ui-overhaul, Property N: <text>`.

1. **Menu commands are valid.** The menu has exactly 6 commands in the specified order, names 1 to 32 of `[a-z0-9_]`, descriptions 1 to 256 characters. Validates 1.1, 1.2.
2. **Keyboards obey the layout rules.** For every keyboard the bot builds: at most 3 buttons per row, labels within the limit, `callback_data` ASCII and 1 to 64 bytes, at most one `primary` button, no unknown style. Validates 13.2, 13.6, 11.2.
3. **Routing stays total and deterministic with UI prompts.** The existing exhaustive product test and reference implementation are extended with `UI_PROMPT`. Validates 2.5, 14.5.
4. **A reply to a known UI prompt is never captured.** For any prompt key, valid or expired, a reply routes to `UI_INPUT`, and an expired one yields only the notice. Validates 14.5.
5. **Confirmation shape.** A text or forward confirmation has exactly one line before the keyboard, contains the file name in `<code>`, has no unescaped `<` or `>` from user text, and the keyboard is `Undo`, `5 Terakhir`, `Hapus` plus a copy row. Validates 3.1, 3.3.
6. **Deletion needs confirmation.** `del:` alone deletes nothing, `dy:` deletes, `dn:` restores, `un:` deletes only the latest capture. Validates 3.4, 3.5.
7. **Reaction failures are isolated.** For any exception from `set_message_reaction`, the capture outcome and the reply are the same as without it. Validates 3.7.
8. **Sources quote stays balanced.** For any answer text and bank list, every chunk from `split_telegram_html` has balanced tags, the expandable quote is never nested and each chunk is at most 4096 characters. Validates 4.1, 4.6.
9. **Notices carry the buttons, alerts do not.** Validates 5.1, 5.4.
10. **No hub screen is empty.** For any LMS store content, every Screen has text and at least one button, and an empty store gives the empty state with `🔄 Sync`. Validates 6.3.
11. **Streaming is throttled and soft.** With a fake clock, at most one draft per `min_interval`, drafts are plain text of at most 4096 characters, any draft error gives the same final answer as no streaming. Validates 10.2, 10.4.
12. **Quiet_Mode.** For any saved outcome, no reply and no buttons are sent and exactly one reaction is set. For any failure the reply is sent. Validates 12.2, 12.3.
13. **Stale buttons change nothing.** For a session prefix, quiz id or capture id that does not match, the stored state is identical before and after the tap. Validates 13.4.
14. **Routine list labels.** Every label starts with the status emoji and is at most 20 characters. Validates 9.1.

Example tests cover the Home_Card text, `/help` and unknown command, LMS notice flows, the study post-quiz buttons and the integration wiring.

## Testing strategy

- Pure builders are tested directly. Handlers are tested with the existing `FakeBot`, `FakeMessage` and `FakeQuery` from `tests/conftest.py` and the real-application harness in `tests/test_routing_followup.py`.
- Each task fixes the existing tests that its change breaks on purpose. Task 11.2 handles any that remain.
- Integration tests build the real application with a fake token and feed real `Update` objects.

## Decisions and open points for the user

1. **`↩️ Undo` and `🗑 Hapus` overlap.** Both delete the note. They are kept because the PRD lists both. Undo is instant and only works while the note is the latest capture. Hapus always asks first. Easy to drop one.
2. **No stop button for streaming.** Not available on PTB 22.8 (Bot API 10.3 feature).
3. **Reaction emoji.** `📝` is not allowed for bots, so `✍` is used.
4. **`📖 Semua Perintah`** is one extra Home_Card row so the shortcut commands stay discoverable now that the menu lists 6.
5. **Media confirmation** adds one collapsed expandable preview line because a one-line confirmation would hide what a voice note or photo contained.
6. **PTB lower bound** moves to 22.7 for button styles.
