# Design Document

## Overview

A new package `app/agent/` adds one tool-calling loop. Free text, photos and agent routines feed it. Everything it can do is a tool in one registry, each with a risk level. The loop is small and the code, not the model, enforces limits, risk and confirmation.

```
Telegram update
  -> gate (allowlist)                       app/security.py        (unchanged)
  -> dispatch.decide_route(facts)           app/routing.py         (+ Route.AGENT, facts.agent_enabled)
       AGENT  -> agent.handlers.agent_message / agent_photo
       others -> unchanged (capture, follow-up, quiz, prompts, commands)
  -> AgentRunner.run(request)
       loop: LlmClient.complete(messages, tools)  <- providers: nim -> gemini -> groq
             for each tool_call: ToolRegistry.execute(call)
                  native tools: memory_*, lms_*, note_save, routine_*
                  mcp tools:    McpClient.call_tool (gerbang-drive)
                  destructive:  stored as PendingAction, loop stops, buttons Ya/Batal
       -> final text -> send (HTML, buttons)
Scheduler tick (30 s, existing)
  -> RoutineEngine -> RoutineRunner._run_agent -> AgentRunner.run(routine mode) -> send unless [[DIAM]]
```

Principles:

- **No new dependency, process or container.** `httpx` talks to providers and to the MCP server. SQLite holds state.
- **Reuse before building.** Routines reuse the existing engine, repo, UI and run log. Memory reads reuse `HindsightReader`. Notes reuse `CaptureService`. LMS tools read `LmsStore`.
- **Code enforces the rules.** Step, call and time limits, argument validation, risk and confirmation live in `app/agent/`, not in the prompt.
- **Fail soft.** A provider, tool, MCP or Telegram error becomes a result or a short notice. It never crashes the bot or leaks a secret.

## Module map

| Module | New or changed | Role |
|---|---|---|
| `app/agent/config.py` | new | `AgentConfig` parsed from `Settings`: providers, limits, MCP settings |
| `app/agent/llm.py` | new | `Provider`, `LlmClient.complete`, fallback, cooldowns, rate limiter |
| `app/agent/limiter.py` | new | sliding-window `RateLimiter` |
| `app/agent/mcp_client.py` | new | minimal Streamable HTTP MCP client |
| `app/agent/tools.py` | new | `Tool`, `Risk`, `ToolRegistry`, argument validation, output cutting |
| `app/agent/tools_memory.py` | new | `memory_banks`, `memory_recall`, `memory_reflect`, `memory_retain` |
| `app/agent/tools_lms.py` | new | `lms_jadwal`, `lms_tugas`, `lms_materi`, `lms_status` |
| `app/agent/tools_notes.py` | new | `note_save` |
| `app/agent/tools_routines.py` | new | `routine_*` tools |
| `app/agent/tools_mcp.py` | new | wraps discovered MCP tools as `Tool`s with risk |
| `app/agent/prompts.py` | new | system prompts (chat mode, routine mode) |
| `app/agent/runner.py` | new | `AgentRunner`: the loop, limits, pending actions |
| `app/agent/context.py` | new | chat context table access, new chat |
| `app/agent/pending.py` | new | pending action table access, tokens, expiry |
| `app/agent/handlers.py` | new | message, photo, `/baru` handlers; `ag:` callbacks; typing and status |
| `app/store.py` | changed | idempotent `agent_turn` and `agent_pending` tables; widen `routine.kind` CHECK to `agent` |
| `app/routing.py`, `app/dispatch.py` | changed | `Route.AGENT`, `agent_enabled` fact, hand-off |
| `app/routines/model.py`, `repo.py`, `ui.py`, `handlers.py`, `parser.py` | changed | kind `agent` |
| `app/routines/runner.py` | changed | `_run_agent` |
| `app/ui/home.py` | changed | `🆕 Obrolan Baru` button |
| `app/config.py` | changed | new settings |
| `app/main.py` | changed | build and wire the agent, register handlers |
| `scripts/mcp_probe.py` | new | manual MCP check |

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `NVIDIA_API_KEY` | empty | primary provider key (secret) |
| `NVIDIA_BASE_URL` | `https://integrate.api.nvidia.com/v1` | |
| `NVIDIA_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | |
| `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_BASE_URL` | empty, empty, `https://generativelanguage.googleapis.com/v1beta/openai` | fallback 1. Model has no default, a key without a model disables it. |
| `GROQ_API_KEY`, `GROQ_MODEL`, `GROQ_BASE_URL`, `GROQ_VISION` | empty, empty, `https://api.groq.com/openai/v1`, `false` | fallback 2 |
| `AGENT_MAX_STEPS` | 6 | 1 to 12 |
| `AGENT_MAX_TOOL_CALLS` | 8 | 1 to 20 |
| `AGENT_TIMEOUT_SECONDS` | 90 | 10 to 300 |
| `AGENT_TOOL_TIMEOUT_SECONDS` | 20 | 2 to 120 |
| `AGENT_TOOL_OUTPUT_CHARS` | 6000 | 500 to 20000 |
| `AGENT_RPM_LIMIT` | 20 | 1 to 40, applies to NIM |
| `AGENT_AUTH_COOLDOWN_SECONDS` | 900 | |
| `AGENT_THINKING` | false | adds `chat_template_kwargs.enable_thinking` for NIM |
| `AGENT_CONTEXT_TURNS` | 8 | 0 to 20 |
| `AGENT_CONTEXT_IDLE_HOURS` | 12 | 1 to 168 |
| `AGENT_ROUTINE_MAX_STEPS`, `AGENT_ROUTINE_TIMEOUT_SECONDS` | 6, 120 | |
| `MCP_SERVER_URL` | empty | e.g. `http://drive-mcp:8000/mcp`. Empty disables MCP tools. |
| `MCP_AUTH_TOKEN` | empty | optional bearer token (secret) |
| `MCP_TOOLS_TTL_SECONDS` | 300 | |
| `MCP_MAX_RESPONSE_BYTES` | 262144 | |

`agent_enabled` is true when at least one provider has a key and a model. Invalid values raise `ConfigError(variable, problem)` without the value.

## Components

### `llm.py`

```python
@dataclass(frozen=True)
class Provider:
    name: str            # "nim" | "gemini" | "groq"
    base_url: str
    api_key: str
    model: str
    vision: bool
    limiter: RateLimiter | None   # only nim

@dataclass(frozen=True)
class ToolCall:  id: str; name: str; arguments: str   # arguments stay a JSON string until validated
@dataclass(frozen=True)
class LlmReply:  content: str; tool_calls: tuple[ToolCall, ...]; provider: str

class LlmClient:
    async def complete(self, messages, tools, *, need_vision=False, deadline: float) -> LlmReply
```

Rules:

- Request body: `model`, `messages`, `tools` (omitted when empty), `tool_choice: "auto"` (only when tools are present), `max_tokens` 4096, `temperature` 0.3. For NIM add `chat_template_kwargs: {"enable_thinking": AGENT_THINKING}`. Never add `name` to messages.
- Reply parsing: `choices[0].message`. `content` may be `null`. `reasoning_content` is dropped. Tool call `arguments` is kept as the raw string.
- Provider order is the fixed order nim, gemini, groq, filtered by: has key and model, not on cooldown, vision when `need_vision`, rate limiter grants a slot within 15 seconds (NIM only).
- Failure handling per provider: network error, timeout, 408, 5xx, 202, empty or malformed reply → next provider. 429 → cooldown `retry-after` (default 60, at most 300) → next. 401 and 403 → auth cooldown → next. 400 and 422 → next provider once, no cooldown. Only exception type, provider name and status code are logged.
- `deadline` is a monotonic time. Each request uses `min(provider timeout 45 s, time left)`. No time left raises `AgentTimeout`.
- All failed → `AgentUnavailable`.
- One `httpx.AsyncClient` is reused. Keys never appear in exceptions that are logged (log type names only).

### `limiter.py`

`RateLimiter(rpm, clock, sleep)`: sliding window of the last 60 seconds. `acquire(max_wait)` returns true when a slot is taken, waiting at most `max_wait`. A fake clock and sleep make it testable.

### `mcp_client.py`

```python
class McpClient:
    def __init__(self, url, token, *, http: httpx.AsyncClient, max_bytes, timeout)
    async def list_tools(self) -> list[McpTool]      # cached by the caller (TTL)
    async def call_tool(self, name, arguments) -> McpResult   # text, is_error
    async def aclose(self)
```

- `_rpc(method, params, *, is_notification=False)`: `POST` JSON-RPC 2.0 with headers `Content-Type: application/json`, `Accept: application/json, text/event-stream`, optional `Authorization: Bearer`, optional `Mcp-Session-Id` and `MCP-Protocol-Version` after initialize.
- `initialize`: sends `initialize` (protocol version `2025-06-18`, client info, empty capabilities), stores `Mcp-Session-Id` from the response header if present (a stateless server returns none), stores the negotiated version, then posts `notifications/initialized` (expects 202).
- Reply reading: `Content-Type: application/json` → parse one object. `text/event-stream` → read lines, collect `data:` payloads, return the JSON-RPC response whose `id` matches, stop reading at that point, never buffer more than `max_bytes`.
- Session recovery: HTTP 404 on a request that carried a session id → drop the session, `initialize` again, repeat once. A second failure raises `McpUnavailable`. A network error or timeout on a `tools/list` or a read tool also reconnects once. A destructive tool is never retried after a timeout, because it may have run.
- 401 and 403 → `McpAuthError` (no retry). Other HTTP errors → `McpUnavailable`. JSON-RPC `error` → `McpError(message)` with a cut message. A tool result with `isError: true` becomes an error result for the model.
- Result text is the concatenation of `content` blocks of type `text`. Other block types become the short marker `[konten non-teks dilewati]`.
- `aclose` sends `DELETE` with the session id (ignored on failure or 405).
- A lock serializes initialize so two tool calls never create two sessions.
- The token never appears in logs or exceptions.
- Because the protocol era of the deployed server cannot be checked from here, the client implements the legacy-compatible flow above and `scripts/mcp_probe.py` verifies it against the real server before deploy. If the probe shows a server that rejects `initialize` with a modern-only error, the client needs a change that is out of scope for this spec and is reported.

### `tools.py`

```python
class Risk(Enum): READ, WRITE, DESTRUCTIVE

@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict            # JSON Schema of the arguments, type "object", at least one property
    risk: Risk
    handler: Callable[[ToolContext, dict], Awaitable[str]]
    status: str             # draft status line, e.g. "🔎 Cari di memori…"
    describe: Callable[[dict], str] | None   # human summary for confirmation

class ToolRegistry:
    def openai_tools(self, *, allow_destructive: bool) -> list[dict]
    async def execute(self, ctx, name, raw_args, *, deadline) -> ToolOutcome
```

- `execute` parses `raw_args` (empty string means `{}`), validates against the schema with a small built-in validator (required keys, types string, integer, number, boolean, array, object, enum, minLength, maxLength, minimum, maximum; unknown keys dropped), and returns `ToolOutcome(kind="result"|"error"|"confirm", text, pending=None)`.
- Risk `DESTRUCTIVE` returns `kind="confirm"` with a `PendingSpec(tool, args, summary)` and never calls the handler.
- Output is cut to `AGENT_TOOL_OUTPUT_CHARS` with the suffix `… [dipotong]`.
- Handler exceptions and timeouts become `kind="error"` with a short Indonesian message. Only the exception type is logged.
- Every native tool has at least one property in its schema (NIM quirk with parameterless tools). Tools without real parameters take an optional `note` string that is ignored.
- Tool names match `^[a-z][a-z0-9_]{0,63}$`.

### Native tools

| Tool | Risk | Source |
|---|---|---|
| `memory_banks` | read | `HindsightReader.discover_banks` |
| `memory_recall(query, bank?)` | read | `HindsightReader.recall`, one bank or all discovered banks in parallel (existing `retrieve_banks`), at most 12 facts, each fact line cut to 300 chars |
| `memory_reflect(query, bank)` | read | new `HindsightReader.reflect` using `POST /v1/default/banks/{bank}/reflect` with `{"query", "budget": "low"}` |
| `memory_retain(content, bank, context?)` | write | new `HindsightWriter` (same base URL and key) using `POST /v1/default/banks/{bank}/memories` with one item `{content, context, update_mode: "append", tags: ["agent"]}` and `async: true`. The bank must be in the discovered list. |
| `lms_jadwal(day)` | read | `app/lms/views` formatters over `LmsStore` |
| `lms_tugas(within_days?)` | read | pending assignments, filtered by deadline |
| `lms_materi(query)` | read | `search_materials` |
| `lms_status(note?)` | read | last sync, counts, snooze |
| `note_save(text)` | write | `CaptureService.save_text` with source `agent` |
| `routine_list(note?)` | read | `RoutineRepo.list_routines` |
| `routine_create(name, kind, schedule, prompt)` | write | validate with `validate_routine`, `RoutineRepo.create_routine` |
| `routine_update(id, name?, schedule?, prompt?)` | write | `RoutineRepo.update_routine`, recompute next run |
| `routine_pause(id)`, `routine_resume(id)` | write | `RoutineEngine.pause` and `resume` |
| `routine_run_now(id)` | write | `RoutineRunner.request_manual` |
| `routine_delete(id)` | destructive | `RoutineRepo.delete_routine` |

`routine_create` schedule shape: `{"type": "once"|"daily"|"weekly", "time": "HH:MM", "date": "YYYY-MM-DD" (once), "weekdays": [1..7] (weekly, Monday is 1), "timezone": "Asia/Makassar"}`. Errors come back as `Error: <rule> <explanation>` so the model can correct itself. A past one-off time returns an error.

### MCP tools (`tools_mcp.py`)

- Each discovered tool becomes `Tool(name="mcp_"+name, ...)` with the server's description and input schema (schema is passed through, `type` forced to `object`, a missing `properties` becomes `{"note": {"type": "string"}}`).
- Risk: `READ` only when `annotations.readOnlyHint` is true and the name has none of `delete remove overwrite move rename write create update`. Everything else is `DESTRUCTIVE`.
- Handler calls `McpClient.call_tool`. Tool name collisions with native tools are impossible by prefix. The registry holds at most 30 MCP tools. If the server lists more, read tools are kept first.
- The `status` line is `🗂 Cari file…` for read tools and `🗂 Siapkan aksi file…` otherwise.
- The tool list is refreshed when the TTL ends. A refresh failure keeps the old list.

### `runner.py`

```python
@dataclass
class AgentRequest:
    text: str
    images: tuple[bytes, ...] = ()      # at most 1, jpeg/png/webp bytes
    mode: Literal["chat", "routine"] = "chat"
    context: list[dict] = []            # prior turns, chat mode only
    on_status: Callable[[str], Awaitable[None]] | None = None

@dataclass
class AgentResult:
    text: str
    pending: PendingAction | None
    used: frozenset[str]                # tool group names: "memory", "lms", "routine", "mcp", "note"
    stopped: str | None                 # "steps" | "calls" | "time" | None
    provider: str | None
```

Loop:

1. Build messages: system prompt (mode, WITA now, bank rules, injection rule, tool-use rules), context turns, the user message (text, plus one `image_url` part with a base64 data URI when there is an image).
2. `deadline = now + timeout`. For `step` in `1..max_steps`: `reply = await llm.complete(...)`. No tool calls → return `reply.content`.
3. Append the assistant message with its `tool_calls`. For each call, in order: if `calls_used >= max_tool_calls` or time is over → append an error result "batas tool tercapai" for the rest and break to the final summary request. Else `on_status(tool.status)`, `execute`, append `{"role": "tool", "tool_call_id", "content"}`.
4. A `confirm` outcome: store the pending action, append a result "menunggu konfirmasi pengguna" for that call and results for any later calls ("dibatalkan, tunggu konfirmasi"), stop the loop and return the confirmation text and the pending action. The model is not called again for that turn.
5. Limits reached: one last call with `tools` omitted and a system hint "rangkum yang sudah ada dan sebutkan apa yang belum selesai". If that fails too, return a fixed short message.
6. In `routine` mode `allow_destructive=False`: destructive tools are not offered, and if requested anyway the result is "butuh konfirmasi, tidak dijalankan".
7. The result `text` has the quiet marker handled by the caller (`routine runner`), not here.

### `context.py`

Table `agent_turn(id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT CHECK (role IN ('user','assistant')), content TEXT NOT NULL, created_at INTEGER NOT NULL)`.

- `recent(now, turns, idle_hours)` returns the last `turns` rows not older than the idle limit, oldest first, as `{"role","content"}`.
- `append(user_text, assistant_text, now)` stores two rows cut to 1500 chars, then deletes rows beyond the newest 40.
- `reset()` deletes all rows. Housekeeping deletes rows older than 7 days.

### `pending.py`

Table `agent_pending(token TEXT PRIMARY KEY, tool TEXT NOT NULL, args TEXT NOT NULL, summary TEXT NOT NULL, created_at INTEGER NOT NULL)`.

- `create(tool, args, summary, now)` returns a 16-character URL-safe random token (`secrets.token_urlsafe(12)`). Callback data `ag:y:<token>` and `ag:n:<token>` stays under 64 bytes.
- `take(token, now)` deletes and returns the row when it is younger than 10 minutes, otherwise returns `None` (single use).
- Housekeeping deletes rows older than 1 hour. At most 5 pending rows exist, the oldest is dropped first.

### `handlers.py`

- `agent_message(update, context)`: builds the request with context, starts a typing task (send `typing` every 4 s) and a `DraftStreamer` (existing `app/ui/streaming.py`) for status lines, runs the agent under the per-chat lock from `dispatch`, stops both in `finally`, appends the turn, and sends the answer through the existing `prepare_html_chunks` and `send_html_reply` helpers with `markup` on the last chunk.
- `agent_photo(update, context)`: pick the size with `pick_photo_size`, download with the capture downloader, build the request with one image and the caption (default text `Apa isi gambar ini? Jelaskan singkat.`), send the answer with `💾 Simpan ke Second Brain`.
- A pending action result shows the confirmation text and `Batal` / `Ya, lanjut` buttons.
- Callbacks `ag:` (pattern `^ag:`): `y:<token>` runs the stored tool through `ToolRegistry.run_confirmed` (skips the risk check, still validates arguments and uses the tool timeout) and edits the message with the result; `n:<token>` edits to `Dibatalkan.`; `s` saves the answer text of the tapped message as a note (`note_save`) and replaces the button with the saved path; `new` clears the context; `lms` and `rt` open `nv:lm` and `nv:rt`.
- Unavailable provider → one-line message `AI lagi penuh, coba lagi sebentar ya.`. Timeout → `Butuh waktu terlalu lama, coba lagi atau pecah jadi permintaan lebih kecil.`
- `/baru` clears the context.
- Nothing logs user text, answers or tool data.

### Routing

`MessageFacts` gets `agent_enabled: bool = False`. In `decide_route` for `TEXT` non-command, after the quiz, edit prompt, UI prompt and answer rules, a new rule: `reply_target is NONE and agent_enabled and not is_forward and not url_only` → `Route.AGENT` (this comes before the existing follow-up rule for an active session, so with the Agent on a plain message goes to the Agent even while an `/ask` session is active). For `PHOTO` and `IMAGE_DOCUMENT` with `agent_enabled` and `reply_target is NONE` → `Route.AGENT`. Everything else is unchanged. `build_facts` sets `agent_enabled` from `bot_data["agent"] is not None`.

### Routine kind `agent`

- `RoutineKind.AGENT = "agent"`. `validate_routine`: purpose 1 to 1000 characters, scope `none`, like `reminder`.
- `Store`: `_allow_routine_kind("agent")` reuses the idempotent CHECK widening used for `lms` (backup `bot.db.pre-agent.bak`, copy table, swap), no version bump.
- `RoutineRunner._run_agent(job)`: build an `AgentRequest(mode="routine", text=routine.purpose)`, run it, send the text unless it is quiet, record `ok` (detail `quiet` when silent) or `failed`. Manual runs prefix ` · manual` as for other kinds and show `Tidak ada yang perlu dilaporkan.` when quiet.
- `routines/ui.py`: kind label `Agent`, edit fields Jadwal, Prompt, Nama. `routines/parser.py`: unchanged except that a text asking for a task with tools maps to `agent` is not attempted; the Agent creates agent routines through `routine_create`.
- Time zone: WITA unless the schedule says otherwise.

### Quiet marker

`QUIET = "[[DIAM]]"`. `is_quiet_reply(text)` is true for empty text, whitespace, or text that equals the marker after stripping spaces, newlines, quotes and backticks and ignoring case. A reply that only contains the marker plus other text is not quiet.

### Storage

Idempotent, no version bump (same approach as the `lms` kind):

- `CREATE TABLE IF NOT EXISTS agent_turn ...` and `agent_pending ...` run in `Store._migrate` on every start.
- The `routine.kind` CHECK widening runs once, inside one transaction, after copying the database to `bot.db.pre-agent.bak`.

## Error handling

| Case | Behavior |
|---|---|
| No provider key | Agent disabled, old routing |
| Provider timeout, 5xx, 429, 202, empty reply | next provider, cooldown on 429 and 401 or 403 |
| All providers fail | one-line busy message, run recorded `failed` for routines |
| Tool error, bad arguments, unknown tool | error result to the model |
| MCP 404 | re-initialize and retry once |
| MCP down | tool error result, Agent says files are unavailable |
| Limits reached | summary call without tools, or fixed message |
| Destructive tool | pending action and buttons, model not called again |
| Expired or used token | toast, nothing changes |
| Telegram draft or typing fails | ignored |
| HTML rejected | plain text fallback |

## Correctness properties

Property tests use Hypothesis with at least 100 examples and the comment `# Feature: personal-agent, Property N: <text>`.

1. **Routing stays total and deterministic with the Agent.** The exhaustive product with the new fact matches an independent reference. With `agent_enabled` false every result equals the old result. Validates 1.1, 1.2, 1.3, 1.4, 1.7.
2. **Loop limits hold.** For any scripted sequence of model replies (any number of tool calls per reply, any failures), the number of model calls is at most `max_steps`, the number of executed tool calls is at most `max_tool_calls`, and the loop ends. Validates 3.2.
3. **Every tool call gets exactly one result.** For any reply with N tool calls, the next request has exactly N tool messages with matching ids, in order, including calls skipped by a limit or a confirmation. Validates 3.4, 10.2.
4. **Provider fallback is correct.** For any list of provider outcomes (ok, timeout, 429 with or without retry-after, 5xx, 401, 400, empty, 202), the reply comes from the first provider that succeeds in fixed order, a 429 puts only that provider on cooldown for the stated time, and all failures raise `AgentUnavailable`. Validates 4.3, 4.4, 4.5, 4.6, 4.7.
5. **Vision routing.** A request with an image never goes to a provider without vision. Validates 4.10, 13.2.
6. **Rate limiter.** For any sequence of acquire calls with a fake clock, no 60-second window holds more than `rpm` grants. Validates 4.9.
7. **No message carries `name`, and secrets never leak.** For random provider keys and MCP tokens, no request body contains `"name"` inside a message, and no log record or exception text contains a key or token. Validates 3.6, 4.12, 15.1.
8. **Argument validation.** For random JSON arguments against random schemas, the validator accepts exactly the arguments that satisfy the schema, drops unknown keys, and reports a readable error otherwise. Validates 3.4.
9. **Output is bounded.** Every tool result sent to the model is at most the limit plus the suffix. Validates 3.5.
10. **Risk classification.** For random MCP tool names and annotations, a tool is `READ` only with the read-only hint and no destructive word in its name. Validates 9.5.
11. **Confirmation is one-time and enforced by code.** A destructive call never runs its handler before a valid token is taken. A token works once, fails after 10 minutes and fails when unknown. Validates 11.1, 11.2, 11.3.
12. **Routine mode never runs destructive tools.** Validates 11.5.
13. **MCP session recovery.** For random sequences of replies (JSON, SSE, 404, timeout, 401), a 404 triggers exactly one re-initialize and one retry, SSE parsing returns the matching response, and no reply larger than the cap is buffered. Validates 9.3, 9.4.
14. **Quiet marker.** `is_quiet_reply` is true exactly for empty text and the bare marker (with quote, backtick, case and whitespace variants), and a routine run sends nothing in that case. Validates 14.3, 14.4.
15. **Chat context.** After any sequence of appends, resets and time jumps, the context sent has at most `turns` rows, none older than the idle limit, in order, each cut to 1500 characters. Validates 2.1, 2.2, 2.3.
16. **Routine tool validation.** For random `routine_create` arguments, a routine is saved exactly when `validate_routine` accepts the mapped values, the stored schedule round-trips, and the 20 routine limit holds. Validates 8.2, 8.6.
17. **Retain only to known banks.** `memory_retain` calls the API only for a discovered bank, with `update_mode` append, content within bounds. Validates 5.2, 5.3.

Example tests cover the end-to-end flows, UI buttons, the probe script output, the routine run with quiet and failed outcomes, and the wiring.

## Testing strategy

- Providers, MCP server and Hindsight are `httpx.MockTransport` fakes. The model is a scripted fake that returns prepared replies. No network.
- The tool loop is tested against a scripted `LlmClient` double. `LlmClient` itself is tested with mock transports.
- Handler tests reuse `FakeBot`, `FakeMessage`, `FakeQuery` and the real-application harness of earlier phases.
- Integration tests build the real application with a fake token and feed real `Update` objects.

## Decisions and open points for the user

1. **Free text no longer saves a note when the Agent is on.** This is what the PRD asks for. The note paths that remain: `/catat`, the `📝 Simpan ke Memori` button, forwards, URL-only messages, voice notes and replies to other messages. Turn the Agent off by removing the provider keys.
2. **NIM rate limit.** The free 40 RPM is shared with Hindsight, so the agent keeps 20 RPM by default. A busy request with several tool steps can reach the limit and fall back to the next provider.
3. **No new dependency.** The MCP client is written with `httpx` to keep memory low. This costs about 200 lines of code that this repo must maintain.
4. **MCP protocol era is unverified.** Run `scripts/mcp_probe.py` against the real server before relying on file tools.
5. **MCP tools default to destructive** unless the server marks them read-only. This costs one extra tap for tools whose hints are missing and is the safe choice.
6. **LMS tools read the local store**, not the MCP server, so schedule and assignments still work when MCP is down.
7. **Streaming of the final answer is not done.** The loop returns a complete answer. Draft status lines show progress. Token streaming can follow.
8. **Photos go to the Agent, not to the note.** The earlier automatic photo note stops when the Agent is on. `💾 Simpan ke Second Brain` saves the answer text, not the image.
