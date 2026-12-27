# Design Document: Follow-up Chat and Course Quiz

## Overview

Two small features on top of the existing bot, with no new runtime dependency, process or container.

1. **Follow-up chat.** A successful `/ask` opens a one-row *session* in `bot.db`. Budi continues by **replying** to any answer message of that session. Each reply is rewritten into a standalone search query, recalled from Hindsight again, and answered with a short window of earlier turns as context.
2. **Course (matkul) quiz.** `/matkul` opens an inline-button picker built from the folders under `courses/`. `/quiz` and `/refresher` build their fact pool from the chosen course only.

### Key Decisions

| Decision | Choice | Why |
| --- | --- | --- |
| How a follow-up is recognized | Telegram **reply** to an answer message of the session | Keeps MVP Requirement 8.8 (plain text is always a note) and cannot mistake a note for a question. A "sticky mode" or time window would capture notes by accident. |
| Where history lives | SQLite rows in `bot.db` (not in memory) | Survives a restart, uses the existing `Store`, tiny (5 turns). |
| What history holds | Question and answer text only; answers cut to 1500 chars | Research on follow-up chat: store only turns, re-retrieve every turn so data stays current and tokens stay low. |
| Window | 5 turns and 6000 characters, complete turns only | Meets the 3 to 5 chained questions target without long-context cost. |
| Finding the right facts for a follow-up | One cheap Router call rewrites the reply into a standalone query before recall | "And the second one?" cannot be searched alone. History alone helps the answer but not the search. |
| Expiry and reset | 30 minutes idle, `/selesai`, or any new successful `/ask` | Prevents context leaking into a new topic. |
| Course list source | `bridge.db` `files` rows under `courses/`, fallback to Hindsight `document_id` | Folder names come from paths, so a new folder needs no config. `bridge.db` also knows files that are still `pending`, which allows a clear "not processed yet" message. |
| Picker UI | Inline buttons, 2 per row, 8 per page, edit in place, short callback data | Telegram limits `callback_data` to 64 bytes and every callback must be answered. |
| Remembered choice | Active Matkul in `bot.db`, used by `/quiz`, `/refresher` and the scheduled refresher | One tap per study session, and the daily refresher follows the current exam focus. |

### Research Notes (Exa)

- Telegram Bot API and python-telegram-bot docs: `callback_data` is 1 to 64 bytes, a callback query must always be answered, and `editMessageText` replaces the message instead of adding clutter. Identical edits raise "message is not modified" and are ignored.
- Telegram bot guides: 5 to 8 items per page, Previous/Next carrying the page number, disable edge buttons, 2 to 3 buttons per row, always a way back, handle stale keyboards politely, keep actions idempotent.
- Conversation memory guides: keep a sliding window of complete turns plus a character cap, never send half a turn, store only questions and answers so every turn retrieves fresh facts, offer a reset command, purge old rows.
- RAG follow-up guides: rewrite the latest message into a standalone query using recent history, skip the rewrite for the first message, fall back to the raw message if the rewrite fails, and treat history as data, not instructions.

## Architecture

```mermaid
flowchart TD
  U[Budi in Telegram] --> GATE[Allowlist gate, group -1]
  GATE --> H1[Commands: /ask /matkul /selesai /quiz /refresher ...]
  GATE --> H2[Quiz reply filter]
  GATE --> H3[Follow-up reply filter]
  GATE --> H4[Capture handler]
  GATE --> CB[Callback: mk:*]

  H1 --> ASK[memory/ask.py: retrieve + answer]
  H3 --> FU[memory/followup.py]
  FU --> HIST[memory/history.py pure window + expiry]
  FU --> ASK
  ASK --> HS[(Hindsight read-only)]
  ASK --> OR[Router]
  FU --> OR
  FU --> ST[(bot.db: ask_session, ask_turn, ask_answer_message)]
  ASK --> ST

  H1 --> STUDY[study/refresher.py]
  CB --> COURSES[study/courses.py: scope, picker, callbacks]
  STUDY --> COURSES
  COURSES --> BR[(bridge.db read-only)]
  COURSES --> HS
  COURSES --> ST2[(bot.db: bot_setting)]
  STUDY --> HS
  STUDY --> OR
```

### Handler Order (group 0, after the gate in group -1)

The follow-up filter sits between the quiz-reply handler and capture. It only matches replies to a known answer message, so every other text still reaches capture.

1. `/start` `/help`, `/last`, `/undo`, delete callback
2. `/ask`, `/refresher`, `/quiz`, `/jawab`
3. **`/matkul`, `/selesai`, matkul callback `^mk:`** (new)
4. Quiz reply handler (existing)
5. **Follow-up reply handler** (new)
6. `/status`, `/model`, unknown command
7. Capture, unsupported

### Follow-up Flow

```mermaid
sequenceDiagram
  participant A as Budi
  participant B as Bot
  participant S as bot.db
  participant H as Hindsight
  participant R as Router
  A->>B: /ask apa itu TF-IDF?
  B->>H: recall (bank selection)
  B->>R: answer (facts only)
  B-->>A: answer (message 101)
  B->>S: open session + turn 1 + message ids [101]
  A->>B: reply to 101: "kalau IDF-nya?"
  B->>S: message 101 -> ACTIVE?
  B->>R: rewrite(turns, message) -> "Apa itu IDF pada TF-IDF?"
  B->>H: recall(standalone query)
  B->>R: answer(history window + fresh facts + message)
  B-->>A: answer (message 102)
  B->>S: append turn 2, ids [102], refresh last_active_at
```

### Picker Flow

```mermaid
stateDiagram-v2
  [*] --> NoScope
  NoScope --> Picker: /quiz or /refresher
  Active --> Quiz: /quiz or /refresher
  Active --> Picker: /matkul
  NoScope --> Picker: /matkul
  Picker --> Picker: Prev / Next (edit in place)
  Picker --> Active: tap matkul via /matkul (set only)
  Picker --> Active: tap matkul via /quiz or /refresher (set and send)
  Picker --> Picker: tap with no material (message + picker again)
  Picker --> Picker: stale button (refresh list)
```

## Components and Interfaces

### `app/memory/history.py` (new, pure functions)

No I/O, so it is the main target for property tests.

```python
MAX_HISTORY_CHARS = 6000
MAX_ANSWER_CHARS = 1500

@dataclass(frozen=True, slots=True)
class Turn:
    seq: int
    question: str
    answer: str

def truncate_answer(text: str, limit: int = MAX_ANSWER_CHARS) -> str: ...
def window_turns(turns: Sequence[Turn], max_turns: int) -> list[Turn]:
    """Newest max_turns turns, oldest first."""
def budget_turns(turns: Sequence[Turn], max_chars: int = MAX_HISTORY_CHARS) -> list[Turn]:
    """Longest newest suffix whose total length fits max_chars; whole turns only."""
def is_expired(last_active_at: datetime, now: datetime, idle_minutes: int) -> bool:
    """True when now - last_active_at > idle_minutes."""
def clean_rewrite(raw_reply: str | None, fallback: str, limit: int = 300) -> str:
    """First non-empty line, quotes stripped, cut to limit; fallback when empty."""

class MessageRoute(Enum):
    COMMAND = "command"
    FOLLOWUP = "followup"
    ENDED = "ended"
    CAPTURE = "capture"

def route_text_message(text: str, reply_to_state: AnswerState | None) -> MessageRoute: ...
```

`route_text_message` is the one place that encodes Requirements 2.1 to 2.3 and 2.5. The Telegram filter calls it, so tests can cover the rule without Telegram objects.

### `app/memory/followup.py` (new)

```python
class FollowupReplyFilter(MessageFilter):
    """True for a non-command text reply to a known answer message (any session state)."""
    def __init__(self, store: Store) -> None: ...

async def rewrite_query(router, turns: Sequence[Turn], message: str) -> str:
    """One Router call, temperature 0, max 120 tokens. Never raises: falls back to message."""

async def followup_reply_handler(update, context) -> None: ...
async def selesai_command(update, context) -> None: ...
```

`followup_reply_handler` steps:

1. Read `reply_to_message.message_id`; `store.answer_message_state(...)`. If `ENDED` (or a race made it unknown) reply `FOLLOWUP_ENDED` and stop. No Router call, no capture.
2. Load the session and `window_turns` then `budget_turns`.
3. `rewrite_query` (skipped only if there are no turns, which cannot happen for an open session but is handled).
4. `retrieve(...)` from `ask.py` with `explicit=session.bank_id`. Failures map to the same texts as `/ask`.
5. `generate_answer(...)` with the history as chat messages, the fresh facts and the message.
6. Send HTML chunks, collect message IDs, then `store.append_turn(...)`.

On any failure before step 6 the session is untouched.

### `app/memory/ask.py` (refactor, behavior unchanged)

The current `answer_question` returns only the rendered reply. It is split so follow-up can reuse the pieces.

```python
@dataclass(frozen=True)
class Retrieval:
    status: Literal["ok", "bank_not_allowed", "hindsight_down", "no_results"]
    facts: list[tuple[str, Fact]]
    banks: list[str]

@dataclass(frozen=True)
class AskResult:
    reply: str            # rendered HTML or plain notice (what is sent today)
    ok: bool              # True only for a real answer
    answer_markdown: str  # text stored in history; "" when not ok
    bank: str | None      # explicit bank from the command

async def retrieve(question, reader, *, explicit: str | None, default_banks=None) -> Retrieval: ...
async def generate_answer(question, facts, router, *, history: Sequence[Turn] = (), standalone: str | None = None) -> str:
    """Raises AIUnavailable. history becomes alternating user/assistant messages."""
async def run_ask(text, reader, router, default_banks=None) -> AskResult: ...
async def answer_question(...) -> str:   # kept, returns run_ask(...).reply
```

`ask_command` calls `run_ask`, sends the chunks while collecting `message.message_id`, and if `ok` and at least one chunk was delivered calls `store.open_ask_session(...)`. Notice replies (usage, no results, errors) never touch the session (Requirement 1.4).

Prompt shape for a follow-up:

```
system: ASK_FOLLOWUP_SYSTEM_PROMPT   (ASK_SYSTEM_PROMPT + "history is context only; answer ONLY from the new facts")
user:   <question 1>        \
assistant: <answer 1>        } window, oldest first, whole turns only
...                         /
user:   Pertanyaan lanjutan: <raw message>
        Diartikan sebagai: <standalone query>
        Fakta:
        1. [bank] (doc) ...
```

For `/ask` the history list is empty, so its prompt is exactly the current one (Requirement 1.3).

### `app/study/courses.py` (new)

```python
BANK_FOLDER = "courses"
PAGE_SIZE = 8

@dataclass(frozen=True)
class Scope:
    kind: Literal["all", "matkul"]
    name: str | None = None
    @property
    def label(self) -> str: ...        # "Semua Matkul" or the folder name

@dataclass(frozen=True)
class CourseFolder:
    name: str
    files: int       # files in bridge.db, any status except deleting
    synced: int

@dataclass(frozen=True)
class CourseList:
    courses: tuple[CourseFolder, ...]
    complete: bool   # False when derived from Hindsight (bridge.db unreadable)

# pure
def matkul_of(path_or_document_id: str) -> str | None: ...
def in_matkul(document_id: str | None, name: str) -> bool: ...
def sort_courses(names: Iterable[str]) -> list[str]: ...
def page_of(items: Sequence[T], page: int, size: int = PAGE_SIZE) -> tuple[list[T], int, int]: ...
def course_token(name: str) -> str: ...          # first 8 hex chars of sha1
def encode_cb(purpose: str, action: str, arg: str = "") -> str: ...
def parse_cb(data: str) -> CallbackAction | None: ...
def build_picker(course_list, page, active, purpose) -> tuple[str, InlineKeyboardMarkup]: ...

# IO
async def load_course_list(settings, reader) -> CourseList: ...
async def matkul_command(update, context) -> None: ...
async def matkul_callback(update, context) -> None: ...
```

Path rules (all pure):

- Accept `drive:courses/<matkul>/...` or `courses/<matkul>/...`.
- `matkul_of` returns the second segment only when at least three segments exist. A file directly under `courses/` returns `None` and counts only for Semua Matkul.
- `in_matkul(doc, name)` compares **whole segments**, so `datamining` never matches `datamining2`. Nested folders (`datamining/week1/x.pdf`) belong to `datamining`.

Callback data format `mk:<purpose>:<action>[:<arg>]`, at most about 20 bytes:

| Field | Values |
| --- | --- |
| purpose | `s` set only (`/matkul`), `q` start quiz, `r` start refresher |
| action | `a` Semua Matkul, `c` choose (arg = token), `p` page (arg = page number) |

Examples: `mk:s:a`, `mk:q:c:3fa9c1d2`, `mk:r:p:2`. Folder names never go into callback data. At tap time the bot reloads the list, maps the token to a name, and treats zero or several matches as a stale button (Requirement 8.7).

Picker layout: `✓ Semua Matkul` row first, then courses two per row, then one navigation row with only the buttons that apply. The page number appears in the message text, so there is no inert button.

Tap handling (always `await query.answer()` first):

| Purpose | Action | Result |
| --- | --- | --- |
| `s` | choose / all | `set_scope`, edit message to `✅ Matkul aktif: X`, no keyboard |
| `q`, `r` | choose / all | edit message to `⏳ Bikin kuis dari X...`, call `send_study(scope)`. On `sent` or `ai_unavailable`: `set_scope`, edit to `✅ Matkul aktif: X`. On `no_material`: edit to the "not processed" text and show the picker again, scope unchanged. On `hindsight_error`: edit to the error text, no picker. |
| any | page | edit same message with the new page |
| any | token not found | answer with a short toast, rebuild the picker |

Editing the keyboard away before sending the quiz also makes a double tap harmless.

### `app/study/refresher.py` (extend)

All new parameters are optional and default to today's behavior, so the existing tests keep passing.

- `load_candidates` is unchanged (it pages `memories/list`). The scan cap `MAX_POOL` goes from 1000 to 3000 so a scoped pool is not truncated as the bank grows. Memory cost is a few MB.
- `select_concepts(..., scope: Scope | None = None)`: filter the pool with `in_matkul` when `scope.kind == "matkul"`. Used IDs are intersected with the pool. If fewer than `min(MIN_FRESH, len(pool))` fresh facts remain, the history of **the pool's IDs only** is cleared (`Store.reset_study_history_for`). For Semua Matkul the existing bank-wide reset stays.
- `send_study(..., scope: Scope | None = None)`: passes `scope.label` to the renderers and returns the same status strings.
- `render_quiz` and `render_refresher` take `scope_label: str | None = None` and prepend `📘 Matkul: <label>` when given.
- `_command` (for `/quiz` and `/refresher`): read the Active Matkul; if none, show the picker with purpose `q` or `r`; otherwise call `send_study`. On `no_material` for a matkul it replies `STUDY_MATKUL_EMPTY` (naming the matkul, adding "belum selesai diproses" when `bridge.db` shows files for it) and shows the picker.
- `send_scheduled_refresher`: use the Active Matkul. If the status is `no_material`, retry once with Semua Matkul.

### Scheduled refresher: options considered

| Option | Behavior | Verdict |
| --- | --- | --- |
| A. Follow Active Matkul, fall back to Semua Matkul when empty | Matches what The user is studying now | **Chosen** |
| B. Always Semua Matkul | Ignores the choice, so the daily message may be about a course he is not studying | Rejected |
| C. Rotate through all courses day by day | Broad coverage but unpredictable before an exam | Rejected for now |
| D. A separate `STUDY_SCHEDULED_MATKUL` env var | Extra config that needs a redeploy to change | Rejected (violates "no config change") |

### `app/monitor/bridge.py` (extend)

```python
def list_course_folders(path: str, bank_folder: str = "courses") -> CourseScan:
    """SELECT rel_path, status FROM files WHERE bank_id = ? AND status != 'deleting'.
    Groups with matkul_of(). Never raises: an unreadable DB returns CourseScan(error=...)."""
```

It reuses `open_readonly`, so the existing `mode=ro` then `immutable=1` fallback and `query_only` apply. It runs through `asyncio.to_thread`. Nothing from this query is sent to the Router (Requirement 15.5).

### `app/store.py` (extend)

New tables are created with `CREATE TABLE IF NOT EXISTS`, and `SCHEMA_VERSION` goes from 1 to 2. Existing tables are untouched.

```python
class AnswerState(Enum): ACTIVE; ENDED; UNKNOWN

def open_ask_session(self, bank_id, question, answer, message_ids, now_iso, max_turns) -> AskSession
def get_ask_session(self, now: datetime, idle_minutes: int) -> AskSession | None   # deletes an expired one
def get_turns(self, session_id) -> list[Turn]
def append_turn(self, session_id, question, answer, message_ids, now_iso, max_turns) -> bool
def end_ask_session(self) -> bool
def answer_message_state(self, message_id, now, idle_minutes) -> AnswerState
def purge_ask_data(self, now, idle_minutes, keep_days=30) -> None
def get_setting(self, key) -> str | None
def set_setting(self, key, value) -> None
def reset_study_history_for(self, bank_id, memory_ids) -> int   # chunks of 500 ids
```

`open_ask_session` and `append_turn` apply `truncate_answer` and `window_turns` semantics in SQL (delete rows older than the newest `max_turns`). `purge_ask_data` runs at startup and whenever a session is opened.

### `app/config.py`, `.env.example`, `README.md`, `app/texts.py`, `app/main.py`

- `Settings.followup_max_turns` (`FOLLOWUP_MAX_TURNS`, default 5, range 1 to 10) and `Settings.followup_idle_minutes` (`FOLLOWUP_IDLE_MINUTES`, default 30, range 1 to 240). `_get_int` gets an optional `maximum` and raises the existing `ConfigError(variable, problem)`, which names the variable and never the value.
- `main.py` registers `matkul`, `selesai`, the `^mk:` callback and the follow-up handler in the order above, and calls `store.purge_ask_data` in `post_init`.
- `HELP_TEXT` gains `/matkul`, `/selesai` and one line about replying to an answer. New texts (all casual Indonesian) include `FOLLOWUP_ENDED`, `FOLLOWUP_CLOSED`, `FOLLOWUP_NONE`, `REWRITE_SYSTEM_PROMPT`, `ASK_FOLLOWUP_SYSTEM_PROMPT`, `MATKUL_PICKER_TITLE`, `MATKUL_ACTIVE_SET`, `MATKUL_STALE`, `MATKUL_LIST_INCOMPLETE` and `STUDY_MATKUL_EMPTY`.

## Data Models

```sql
CREATE TABLE IF NOT EXISTS ask_session (
    id             INTEGER PRIMARY KEY CHECK (id = 1),   -- at most one session
    session_id     TEXT NOT NULL,                        -- uuid4 hex
    bank_id        TEXT,                                 -- fixed bank, NULL = auto routing
    created_at     TEXT NOT NULL,                        -- ISO-8601 WITA
    last_active_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ask_turn (
    session_id TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    question   TEXT NOT NULL,
    answer     TEXT NOT NULL,                            -- at most 1500 chars
    PRIMARY KEY (session_id, seq)
);

CREATE TABLE IF NOT EXISTS ask_answer_message (
    message_id INTEGER PRIMARY KEY,                      -- Telegram message id (single private chat)
    session_id TEXT NOT NULL,
    created_at TEXT NOT NULL                             -- purged after 30 days (Requirement 2.6)
);

CREATE TABLE IF NOT EXISTS bot_setting (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
```

Active Matkul is `bot_setting['active_scope']` holding JSON: `{"kind": "all"}` or `{"kind": "matkul", "name": "datamining"}`. A missing row means no choice yet. JSON keeps folder names with any character safe.

State rules:

- A session exists while its `ask_session` row exists. Ending, replacing or expiring a session deletes the row and its `ask_turn` rows (the text) but leaves `ask_answer_message` rows, so a later reply is recognized as `ENDED` instead of being saved as a note.
- `answer_message_state`: no row means `UNKNOWN`. A row whose `session_id` equals the current non-expired session means `ACTIVE`. Any other row means `ENDED`.
- Only the newest `FOLLOWUP_MAX_TURNS` turns are kept.

## Error Handling

| Situation | Behavior |
| --- | --- |
| Reply to an ended, expired or replaced answer | `FOLLOWUP_ENDED` ("Obrolan itu sudah selesai. Ketik /ask <pertanyaan> buat mulai lagi."). Not saved as a note, no Router call. |
| Rewrite call fails or returns garbage | Use the raw message as the query and continue. |
| Hindsight down during a follow-up | `ASK_HINDSIGHT_DOWN`. Session and turns unchanged. |
| No facts for a follow-up | `ASK_NO_RESULTS`. No answer call. Session unchanged. |
| All AI keys and models fail | `ASK_AI_UNAVAILABLE`. Session unchanged. |
| Telegram rejects the HTML | Existing `send_html_reply` plain-text fallback. |
| Saving the turn fails after the answer was sent | Log the error type only. The answer stays visible, the turn is lost. |
| `bridge.db` unreadable | Course list from Hindsight `document_id` values, with `MATKUL_LIST_INCOMPLETE`. |
| Both `bridge.db` and Hindsight fail while building the picker | Picker shows only Semua Matkul plus a note. |
| Stale or unknown picker button | Toast `MATKUL_STALE`, picker rebuilt from the current list. |
| "Message is not modified" on edit | Ignored. |
| Matkul has no ingested fact | `STUDY_MATKUL_EMPTY` plus picker. Active Matkul and waiting quiz unchanged. |
| Invalid `FOLLOWUP_*` variable | Exit code 2 naming the variable, never its value. |
| Unexpected exception in a new handler | Existing global handler: log and reply `INTERNAL_ERROR`. The session is kept. |

Logging rule: question, answer and folder content are never logged. Only exception type names and counts are.

## Testing Strategy

The code is mostly pure functions plus thin Telegram glue, so property-based testing fits the pure core and example tests cover the glue.

- **Property-based tests** use **Hypothesis** as a dev-only dependency (`requirements-dev.txt`). Each property runs at least 100 examples (`@settings(max_examples=100)` or higher). Each test carries a comment `# Feature: followup-chat-and-course-quiz, Property N: <title>`.
- **Unit and example tests** (pytest, fakes for Hindsight, Router and bot as in the existing suite, `httpx.MockTransport` where needed):
  - `/ask` opens a session, notice replies do not, a new `/ask` replaces it, and the `/ask` prompt contains no earlier turn.
  - Follow-up flow with fake Router and reader: rewrite output is used for recall, the history reaches the answer call, failures leave the session unchanged.
  - Picker text and keyboard for 0, 1, 8, 9 and 17 courses, active check mark, stale token, `message is not modified`.
  - `/quiz` and `/refresher` with and without an Active Matkul, picker purposes `q` and `r`, empty-material reply with and without pending files.
  - Scheduled refresher: Active Matkul, fallback to Semua Matkul, no picker.
  - `/help` lists the new commands. Handler order: a reply to the quiz message goes to grading, a reply to an answer goes to follow-up, a plain note still goes to capture, a command is never a follow-up.
- **Integration tests** use a fixture `bridge.db` with the real `files` schema (the gerbang-drive layout used by the existing monitor tests) and an in-memory `Store`.
- **Smoke checks**: the schema upgrade runs twice on the same file, new tables exist, `PRAGMA user_version = 2`.
- **Manual check after deploy** (cannot be automated): ask, reply twice, wait past the idle time, reply again; add a new course folder in FileBrowser with one file and open `/matkul`.

## Correctness Properties

A property is a statement that holds for every valid input. Each one below becomes one Hypothesis test with at least 100 examples. Criteria classified as examples, edge cases, smoke or integration checks are covered by the unit and integration tests listed in the Testing Strategy, not here.

### Property 1: History window respects turn and character limits

*For any* list of turns, any `max_turns` from 1 to 10 and the 6000-character budget, `budget_turns(window_turns(turns, max_turns))` returns turns that are a contiguous run ending at the newest turn, keep their original order, number at most `max_turns`, have a total length (question plus answer) of at most 6000 characters, and never contain a partial turn.

**Validates: Requirements 4.1, 4.2**

### Property 2: Stored turns are the newest turns, truncated, in a single session

*For any* sequence of `open_ask_session` and `append_turn` calls with arbitrary question and answer texts and any `max_turns` from 1 to 10, the store holds exactly one session row, the stored turns are the last `min(n, max_turns)` turns of the current session in order, every stored answer is at most 1500 characters and is a prefix of the original answer, and `last_active_at` equals the time of the latest call.

**Validates: Requirements 1.2, 3.5, 4.1, 4.3, 15.1**

### Property 3: Expiry follows the idle limit and removes the text

*For any* last-activity time, current time and `idle_minutes` from 1 to 240, `is_expired` is true exactly when the elapsed time is greater than `idle_minutes` minutes. *For any* stored session that satisfies that condition, `get_ask_session` returns no session and no question or answer text of it remains in `ask_turn`.

**Validates: Requirements 4.4, 4.5**

### Property 4: Message routing is total and follows the rules

*For any* message text and any reply-target state (no reply, unknown message, active answer, ended answer), `route_text_message` returns `COMMAND` exactly when the text starts with `/`; otherwise `FOLLOWUP` exactly when the target is an active answer, `ENDED` exactly when the target is an ended answer, and `CAPTURE` in every other case, including a message that is not a reply.

**Validates: Requirements 2.1, 2.2, 2.3, 2.5**

### Property 5: A rewrite always yields a usable query

*For any* Router reply (none, empty, whitespace, quoted, multi-line or very long) and any non-empty fallback message, `clean_rewrite` returns a non-empty string of at most 300 characters. When the reply has no usable line, the result equals the first 300 characters of the fallback.

**Validates: Requirements 3.2**

### Property 6: The course name comes from the path

*For any* list of non-empty path segments without `/`, a path `courses/<m>/<rest...>/<file>` with at least three segments, with or without the `drive:` prefix, gives `matkul_of` equal to `<m>`. A path with exactly two segments, or one outside `courses/`, gives `None`. *For any* set of document IDs, each ID under `courses/` belongs to exactly one of: one course, or the root-level files.

**Validates: Requirements 7.2, 7.3**

### Property 7: Course ordering is stable and case-insensitive

*For any* collection of course names, `sort_courses` returns each distinct name once, ordered case-insensitively, gives the same result for every permutation of the input, and returns the same list when applied to its own output.

**Validates: Requirements 7.4**

### Property 8: Pagination covers every item exactly once

*For any* number of items and any requested page number, `page_of` clamps the page into range, returns at most 8 items, and the concatenation of all pages equals the input in order. The Previous button is shown exactly when the page is not the first, and the Next button exactly when it is not the last.

**Validates: Requirements 8.3**

### Property 9: Callback data is small, reversible and stable under list changes

*For any* purpose, action and Unicode course name (including very long names), the encoded callback data is at most 64 bytes in UTF-8, and `parse_cb(encode_cb(x))` returns `x`. *For any* list of course names that contains a name whose token is unique in the list, resolving that token returns the name regardless of the order of the list and of other names added to it; when the token is not unique or absent, resolution returns `None` so the tap is treated as stale.

**Validates: Requirements 8.6**

### Property 10: The study pool is exactly the chosen course

*For any* set of facts with generated document IDs, any course name and any random seed, the pool for `Scope(matkul, name)` contains exactly the facts whose document ID path lies inside `courses/<name>/` by whole path segment (so `datamining` never matches `datamining2`), the pool for Semua Matkul contains every fact, the facts chosen by `select_concepts` are all members of the pool, and when at least four facts in the pool were not used in the last 30 days the chosen facts contain none that were.

**Validates: Requirements 9.4, 9.5, 9.6, 10.1**

### Property 11: Resetting history touches only the pool

*For any* two disjoint sets of fact IDs with recorded history, clearing the history for the first set removes every entry of the first set and leaves every entry of the second set, including its timestamps, unchanged.

**Validates: Requirements 10.2**

### Property 12: The active scope survives a restart

*For any* scope, either Semua Matkul or a course whose name is any Unicode string, `set_scope` followed by `get_scope` returns an equal scope, and so does closing and reopening the database file between the two calls.

**Validates: Requirements 13.1, 13.2**

### Property 13: Every study message names its scope

*For any* scope label, concepts and quiz, the rendered quiz text and the rendered refresher text both contain `📘 Matkul: <label>`.

**Validates: Requirements 9.7**

### Property 14: Invalid follow-up settings are rejected without echoing the value

*For any* string assigned to `FOLLOWUP_MAX_TURNS` or `FOLLOWUP_IDLE_MINUTES`, parsing returns the integer when it is inside the allowed range (1 to 10 and 1 to 240), uses the default when the variable is unset, and otherwise raises `ConfigError` whose message names the variable and does not contain the value.

**Validates: Requirements 4.7**

### Test Mapping

| Property | Test (file `tests/test_properties_followup.py` unless noted) |
| --- | --- |
| 1 | `test_history_window_limits` |
| 2 | `test_stored_turns_are_newest_truncated_single_session` |
| 3 | `test_expiry_follows_idle_limit_and_deletes_text` |
| 4 | `test_message_routing_total_and_correct` |
| 5 | `test_clean_rewrite_always_usable` |
| 6 | `test_matkul_from_path` (`tests/test_properties_courses.py`) |
| 7 | `test_sort_courses_stable` (`tests/test_properties_courses.py`) |
| 8 | `test_pagination_covers_all_items` (`tests/test_properties_courses.py`) |
| 9 | `test_callback_data_roundtrip_and_stability` (`tests/test_properties_courses.py`) |
| 10 | `test_scoped_pool_and_selection` (`tests/test_properties_courses.py`) |
| 11 | `test_scoped_history_reset` (`tests/test_properties_courses.py`) |
| 12 | `test_scope_survives_restart` (`tests/test_properties_courses.py`) |
| 13 | `test_render_contains_scope_label` (`tests/test_properties_courses.py`) |
| 14 | `test_followup_settings_validation` (`tests/test_properties_followup.py`) |
