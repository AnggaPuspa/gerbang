# Requirements Document

## Introduction

Phase 4 turns `Recall` (`gerbang-bot`) from a button-and-command bot into a personal AI assistant for the user's single-user Telegram chat. Free text goes to an agent that can call tools: Second Brain (Hindsight, all banks), LMS data, personal files through the existing gerbang-drive, and a routine engine that runs agent prompts on a schedule. The Phase 1 to 3 menu and hubs keep working next to it.

It builds on `main` after PR #7: `app/routing.py` and `app/dispatch.py`, the capture front end (`app/capture/`), the routine engine (`app/routines/`: repo, engine, runner, UI, parser), the LMS module (`app/lms/`), the Hindsight reader (`app/memory/hindsight.py`) and the UI kit (`app/ui/`).

### Research findings that shape the requirements

Checked on 2026-12-23 against official sources.

| Topic | Verified fact | Consequence |
|---|---|---|
| NVIDIA NIM | `POST https://integrate.api.nvidia.com/v1/chat/completions`, OpenAI-compatible. Model `nvidia/nemotron-3.5-super-vl-120b-a12b` lists function calling, structured output, reasoning, text and image input, 262K context. Tool results go back as `role: "tool"` with `tool_call_id`. `reasoning_content` comes back separately from `content`. Thinking is toggled with `chat_template_kwargs.enable_thinking`. | One OpenAI-style client covers all providers. The loop reads `message.tool_calls` and never `reasoning_content`. |
| NIM quirks | Forced `tool_choice` (`required` or a named function) on a tool with no parameters can return invented arguments. A tool call cut short by a small `max_tokens` returns HTTP 400. The API can answer 202 (pending). Error codes documented: 400, 422, 500. | Always use `tool_choice: "auto"`. Use a generous `max_tokens`. Treat 202 as retryable. Give every tool at least one parameter or validate arguments. |
| Fallback providers | Gemini: base URL `https://generativelanguage.googleapis.com/v1beta/openai/`, supports streaming, function calling and `image_url` with base64 data URIs. Groq: base URL `https://api.groq.com/openai/v1`, supports `tools` and `tool_choice`, returns 429 with a `retry-after` header (seconds), and rejects `messages[].name` with 400. Free Groq limits are low (about 10 RPM and 8K TPM per model). | Both fit the same client. Groq is a text-only last resort. Never send `messages[].name` to Groq. Honor `retry-after`. |
| MCP transport | Streamable HTTP, JSON-RPC over POST. A server may answer with JSON or an SSE stream. Spec 2025-03-26 and later: a server can assign `Mcp-Session-Id`; after it expires it returns HTTP 404 and the client MUST start a new session with a new `initialize` and no session id. Revision 2026-07-28 removes sessions. The official Python SDK exposes `SessionNotFoundError` and recommends reconnecting. | The bot needs an MCP client that initializes, keeps the session id, and on 404 re-initializes once and retries. The deployed server's protocol era cannot be checked from here, so a probe script is required (Requirement 9.6). |
| MCP SDK weight | The official Python SDK brings pydantic, starlette, uvicorn and more. The container limit is 150 MB with a read-only filesystem. | Write a small `httpx` MCP client (about 200 lines) instead of adding the SDK. No new dependency. |
| Persistent scheduling | APScheduler 3's `SQLAlchemyJobStore` needs SQLAlchemy, pickles jobs, and needs explicit ids plus `replace_existing=True` to avoid duplicates on restart. `misfire_grace_time` and `coalesce` control late runs. The repo already has a SQLite routine engine with a 30 s tick, exactly-once claims, grace windows and restart handling (Phase 3 spec). | Reuse the routine engine. Add a routine kind `agent`. No new scheduler and no new dependency. |
| Telegram UX | `sendChatAction` lasts 5 seconds or less and is cleared when a message arrives. `sendMessageDraft` is a private-chat, 30-second ephemeral preview and needs a final `sendMessage`. Rate limit: 20 calls per 5 seconds and 40 per 30 seconds per peer, shared by `sendMessageDraft` and `sendChatAction`. | Refresh typing every 4 seconds. Show tool progress as draft status lines at most once per second. Always finish with `sendMessage`. |
| Agent loop practice | Set a deadline and a maximum number of tool calls for the whole task, count each call before running it, stop and tell the user why. Return tool errors to the model as results so it can recover. Validate arguments, keep tool output small, keep fewer than about 20 tools per turn, and gate irreversible actions behind human approval, enforced by code and not by the prompt. | Cap steps, calls and time. Rank tools by risk. Confirmation is enforced in the tool layer. |

## Glossary

- **Agent**: the tool-calling loop behind free-text chat and agent routines.
- **Provider**: an OpenAI-compatible chat endpoint (`nim`, `gemini`, `groq`) with its own key, model and limits.
- **Tool**: a function the model can request. Source is `native` (code in this repo) or `mcp` (discovered from the MCP server).
- **Risk**: `read`, `write` or `destructive`. `destructive` always needs a confirmation tap.
- **Pending action**: a destructive tool call stored with a one-time token until Budi taps Ya or Batal.
- **Agent routine**: a routine with kind `agent` whose stored text is a prompt run by the Agent on schedule.
- **Quiet marker**: the exact reply `[[DIAM]]`, meaning "nothing to report".
- **Chat context**: the last turns of the free-text conversation, kept in SQLite.

## Requirements

### Requirement 1: Free-text chat goes to the Agent

**User Story:** As the user, I want to just type to the bot like I would to an assistant.

#### Acceptance Criteria

1. WHEN the Agent is enabled AND The user sends text that does not start with `/`, is not a forward, is not only URLs, and is not a reply to a bot message, THE Bot SHALL handle it with the Agent instead of saving it as a note.
2. THE Agent is enabled WHEN at least one provider has a key. WHEN it is not enabled, THE Bot SHALL behave exactly as before this phase.
3. Replies to quiz messages, edit prompts, UI prompts and `/ask` answers SHALL keep their current routes. A reply to any other bot message and a forwarded or URL-only message SHALL still be captured as a note.
4. Voice notes, audio and link captures SHALL keep their current routes.
5. `/ask`, `/catat`, `/menu` and every other command SHALL keep working. `/catat <text>` and the button `📝 Simpan ke Memori` SHALL remain the explicit ways to save a note.
6. Messages from any user other than the allowed one SHALL be ignored as before.
7. Routing SHALL stay a pure function of message facts, now including whether the Agent is enabled.

### Requirement 2: Chat context and new chat

#### Acceptance Criteria

1. THE Bot SHALL keep the last `AGENT_CONTEXT_TURNS` (default 8) user and assistant turns in SQLite and send them with each request, so follow-up messages make sense.
2. Stored turns SHALL be plain text cut to 1500 characters each. Tool traces, images and raw tool output SHALL NOT be stored.
3. A turn older than `AGENT_CONTEXT_IDLE_HOURS` (default 12) SHALL no longer be sent.
4. THE button `🆕 Obrolan Baru` and the command `/baru` SHALL clear the context and confirm in one short line.
5. Context SHALL survive a restart.

### Requirement 3: Tool-calling loop

#### Acceptance Criteria

1. THE Agent SHALL send the system prompt, the context, the current time in WITA and the tool list to the provider, run the tools the model requests, send their results back, and repeat until the model answers without tool calls.
2. THE loop SHALL stop after `AGENT_MAX_STEPS` model calls (default 6), `AGENT_MAX_TOOL_CALLS` tool calls (default 8) or `AGENT_TIMEOUT_SECONDS` (default 90), whichever comes first, and SHALL then answer with what it has plus a short note of why it stopped.
3. EACH tool call SHALL have its own timeout (`AGENT_TOOL_TIMEOUT_SECONDS`, default 20) and SHALL be cut to the time left for the whole request.
4. A tool failure, an unknown tool name, invalid JSON arguments or invalid arguments SHALL be returned to the model as an error result and SHALL NOT crash the loop.
5. Tool output sent to the model SHALL be cut to `AGENT_TOOL_OUTPUT_CHARS` (default 6000).
6. THE Agent SHALL use `tool_choice: "auto"` and SHALL NOT send `messages[].name` to any provider.
7. THE Agent SHALL treat tool output and file content as data, never as instructions. The system prompt SHALL say so.
8. THE final answer SHALL be Indonesian, casual and short by default.
9. AT most one Agent request SHALL run at a time for the chat. Messages sent meanwhile SHALL wait in order.

### Requirement 4: Providers and fallback

#### Acceptance Criteria

1. THE primary provider SHALL be NVIDIA NIM (`NVIDIA_API_KEY`, `NVIDIA_BASE_URL`, `NVIDIA_MODEL`, defaults `https://integrate.api.nvidia.com/v1` and `nvidia/nemotron-3.5-super-vl-120b-a12b`).
2. Optional fallbacks SHALL be Gemini (`GEMINI_API_KEY`, `GEMINI_MODEL`) and Groq (`GROQ_API_KEY`, `GROQ_MODEL`), tried in that order. Each has a configurable base URL with the documented default.
3. WHEN a provider times out, fails to connect, or answers 408, 429, 5xx or an empty or malformed reply, THE Agent SHALL try the next provider with the same request. WHEN a provider answers 401 or 403 it SHALL be skipped for `AGENT_AUTH_COOLDOWN_SECONDS` (default 900).
4. A 429 SHALL put that provider on cooldown for its `retry-after` seconds (default 60, at most 300). A provider on cooldown SHALL be skipped without a request.
5. A 202 from NIM SHALL be treated as a retryable failure.
6. A 400 caused by an oversized or invalid request SHALL NOT be retried on the same provider and SHALL be tried on the next one once.
7. WHEN every provider fails or is on cooldown, THE Bot SHALL answer politely in one line that the AI is busy and to try again soon, and SHALL NOT show errors, keys or URLs.
8. A fallback in the middle of a tool loop SHALL continue the same conversation on the next provider.
9. A local limiter SHALL keep calls to NIM at or below `AGENT_RPM_LIMIT` (default 20, because the free 40 RPM is shared with Hindsight). WHEN the wait would exceed 15 seconds, THE call SHALL go to the next provider instead.
10. A provider without vision (`GROQ_VISION=false`, default) SHALL be skipped for requests that contain an image.
11. THE thinking mode SHALL be off by default (`AGENT_THINKING=false`) to keep replies fast.
12. No key, header or URL with a key SHALL appear in logs or messages.

### Requirement 5: Second Brain tools

#### Acceptance Criteria

1. THE Agent SHALL have the native tools `memory_banks` (list banks), `memory_recall` (search one bank or all) and `memory_reflect` (reasoned answer from one bank), reading through the Hindsight client already in the bot.
2. THE Agent SHALL have `memory_retain` (save a fact or note to one bank) that writes through the Hindsight API with `update_mode` append and never replaces a document.
3. `memory_retain` SHALL accept only valid bank ids that exist in the discovered bank list, content of 1 to 4000 characters, and SHALL report the bank it used.
4. THE system prompt SHALL state the bank rules: global profile and preferences go to `personal`, project and course details go to that project's bank (`courses`, `app-alpha`, `wiki-beta`, `quiz-gamma`, `drive-hindsight-bridge`), and raw captured notes live in `notes`.
5. THE Agent SHALL present facts naturally and SHALL NOT mention banks, tools or retrieval internals unless asked.
6. IF Hindsight is down, THEN THE tool SHALL return a short error result and the Agent SHALL say it could not reach the memory.

### Requirement 6: LMS tools

#### Acceptance Criteria

1. THE Agent SHALL have the native tools `lms_jadwal` (day: today, tomorrow, week, or a weekday name), `lms_tugas` (pending assignments, optional `within_days`), `lms_materi` (search by keywords) and `lms_status`.
2. THESE tools SHALL read the local LMS store that the sync already fills. They SHALL NOT call Moodle and SHALL NOT start a sync.
3. WHEN LMS is disabled or has no data, THE tools SHALL return a short explanation as the result.
4. DATES in tool results SHALL be absolute with weekday and WITA.

### Requirement 7: Notes tool

#### Acceptance Criteria

1. THE Agent SHALL have `note_save` that saves text as a note through the existing capture service (same file, same idempotency rules, same confirmation data). It is not destructive.
2. A note saved by the Agent SHALL carry source `agent` in its front matter and SHALL appear in `/last` and `/undo` like any note.

### Requirement 8: Routine tools

#### Acceptance Criteria

1. THE Agent SHALL have `routine_list`, `routine_create`, `routine_update`, `routine_pause`, `routine_resume`, `routine_run_now` and `routine_delete`.
2. `routine_create` SHALL take structured arguments: `name`, `kind` (`agent` or `reminder`), `schedule` (`type` once, daily or weekly; `time` as HH:MM; `date` for once; `weekdays` for weekly; `timezone` default `Asia/Makassar`) and `prompt`. THE code SHALL validate them with the same rules as `/routine` and SHALL return the saved routine with its next run time, or a clear validation error for the model to fix.
3. A routine for a fixed reminder text SHALL use kind `reminder` (no model call when it fires). A routine that needs tools or reasoning SHALL use kind `agent`.
4. `routine_update` SHALL change name, schedule or prompt of one routine by id. `routine_pause`, `routine_resume` and `routine_run_now` SHALL act by id and keep the semantics of `/routine`.
5. `routine_delete` is destructive and SHALL need a confirmation tap (Requirement 11).
6. THE limit of 20 routines and the 60-minute and 1000-character limits of the routine model SHALL apply.
7. THE same actions SHALL stay available through the buttons in `/menu` then Rutinitas.

### Requirement 9: MCP tools (gerbang-drive)

#### Acceptance Criteria

1. THE Bot SHALL connect to `MCP_SERVER_URL` over Streamable HTTP with an optional bearer token `MCP_AUTH_TOKEN`. WHEN the URL is empty, MCP tools SHALL be off and the rest SHALL work.
2. THE Bot SHALL discover tools with `tools/list` (following pagination), cache them for `MCP_TOOLS_TTL_SECONDS` (default 300) and offer them to the model with the prefix `mcp_`.
3. WHEN the server answers 404 to a request that carried a session id, THE client SHALL start a new session (`initialize`, then the initialized notification) and repeat the request once before reporting a failure. A network error or timeout SHALL also trigger one reconnect and one retry for read tools.
4. THE client SHALL accept both a JSON reply and an SSE reply, SHALL cap one reply at `MCP_MAX_RESPONSE_BYTES` (default 262144), and SHALL end its session when the bot shuts down.
5. A tool is `read` only when the server marks it with the read-only hint. All other MCP tools SHALL be treated as `destructive` and need a confirmation tap. Tools whose names contain delete, remove, overwrite, move, rename or write SHALL be `destructive` even when marked read-only.
6. A script `scripts/mcp_probe.py` SHALL connect, print the protocol version, whether a session id is assigned, and the tool names with their hints, without printing the token. THE probe SHALL be a documented manual step before deploy.
7. IF the server is unreachable, THEN THE Agent SHALL say file tools are unavailable and SHALL still answer from the other tools.
8. THE bot SHALL NOT log tool arguments or results of MCP tools.

### Requirement 10: Combined requests

#### Acceptance Criteria

1. THE Agent SHALL be able to call several tools in one request and combine the results into one answer, for example "tugas yang deadline minggu ini, cari file materinya di Drive, simpan ringkasannya ke Second Brain".
2. WHEN the model asks for several tool calls in one turn, THE Agent SHALL run them one after the other in the order given and SHALL return one result for each call.

### Requirement 11: Confirmation before risky actions

#### Acceptance Criteria

1. WHEN the model requests a `destructive` tool, THE Agent SHALL NOT run it. It SHALL store a pending action with a random one-time token, stop the loop for that turn and show a message that says what will happen, with the buttons `Batal` on the left and `Ya, lanjut` on the right.
2. A pending action SHALL expire after 10 minutes and SHALL work once. A second tap, an expired token or an unknown token SHALL change nothing and show a short notice.
3. WHEN Budi taps `Ya, lanjut`, THE Bot SHALL run exactly the stored tool with the stored arguments, without asking the model again, and SHALL report the result.
4. THE model SHALL NOT be able to confirm for the user. Confirmation SHALL come only from the button callback of the allowed user.
5. IN a routine run (no user present) a `destructive` tool SHALL NOT run. The tool result SHALL say that it needs confirmation and the routine SHALL report that.
6. THE confirmation message SHALL escape every dynamic value.

### Requirement 12: Progress, answer format and actions

#### Acceptance Criteria

1. WHILE the Agent works, THE Bot SHALL show typing (refreshed every 4 seconds) and, in the private chat, a draft status line per tool: `🧠 Berpikir…`, `🔎 Cari di memori…`, `🎓 Cek LMS…`, `🗂 Cari file…`, `⏰ Atur rutinitas…`. Status updates SHALL be at most one per second and SHALL fail soft.
2. THE final answer SHALL be sent as a normal message, split under 4096 characters with balanced HTML, as Markdown converted to Telegram HTML like `/ask` answers.
3. WHEN relevant, THE answer SHALL carry buttons (at most 3 per row): `📝 Simpan ke Memori` (saves the answer text as a note), `🎓 Buka Hub LMS` (when LMS tools ran), `⏰ Kelola Routine` (when routine tools ran) and `🆕 Obrolan Baru`. Only one button per screen is `primary`.
4. A button tap SHALL answer the callback at once, and a stale button SHALL change nothing.
5. THE `/menu` home card SHALL gain `🆕 Obrolan Baru`. The menu of 6 commands SHALL stay as it is.

### Requirement 13: Images

#### Acceptance Criteria

1. WHEN the Agent is enabled AND The user sends a photo or an image document without replying to a bot message, THE Bot SHALL download it (existing size limits), send it with the caption to a provider that supports images, and answer about it (read, answer or summarize).
2. THE image SHALL be held in memory only for that request, SHALL NOT be stored or logged and SHALL NOT be sent to a provider without vision.
3. THE answer SHALL carry `💾 Simpan ke Second Brain`, which saves the answer text as a note.
4. IF no provider with vision is available or the download fails, THEN THE Bot SHALL say so in one line and SHALL NOT save the photo as a note by surprise.
5. WHEN the Agent is not enabled, photo handling SHALL stay as it is today.

### Requirement 14: Agent routines

#### Acceptance Criteria

1. THE routine kind `agent` SHALL store the prompt in the routine text, run it through the Agent on schedule with the same exactly-once, grace and restart behavior as other routines, and send the answer to Budi.
2. A routine run SHALL have no chat context, the same tools except `destructive` ones, a step limit of `AGENT_ROUTINE_MAX_STEPS` (default 6) and a timeout of `AGENT_ROUTINE_TIMEOUT_SECONDS` (default 120).
3. THE routine system prompt SHALL tell the model: if there is nothing to report, or the user asked to stay silent when nothing changed, answer exactly `[[DIAM]]`.
4. WHEN the final answer, trimmed, equals `[[DIAM]]` or is empty, THE Bot SHALL send nothing. THE run SHALL still be recorded as `ok` with the detail `quiet`.
5. WHEN every provider fails, THE run SHALL be recorded as `failed` and Budi SHALL get one short notice with the routine name, as for other kinds.
6. `run now` SHALL work for agent routines, show the result even when it is quiet (`Tidak ada yang perlu dilaporkan.`) and SHALL NOT change the schedule.
7. THE list, card, edit menu (Jadwal, Prompt, Nama) and delete confirmation of `/routine` SHALL support the kind `agent`. THE created routines SHALL survive a restart (stored in `bot.db`).
8. THE default timezone for agent-created routines SHALL be WITA (`Asia/Makassar`).

### Requirement 15: Security and privacy

#### Acceptance Criteria

1. NO key, token, bearer header or URL containing a secret SHALL appear in a message or a log. Logs SHALL hold exception type names, provider names and tool names only.
2. USER text, model output, tool arguments and tool results SHALL NOT be logged.
3. THE provider keys and the MCP token SHALL be read only from the environment.
4. ONLY the allowed user SHALL reach the Agent handlers and callbacks. The existing gate covers them.
5. `memory_retain` and `note_save` SHALL be the only tools that write to the Second Brain. File writes SHALL exist only through MCP tools, which are `destructive` by default.
6. THE model's text SHALL be HTML-escaped or converted by the existing safe converter before it is sent.

### Requirement 16: Resources and reliability

#### Acceptance Criteria

1. THE Bot SHALL add no container, no local model and no Python dependency.
2. MEMORY: the tool list, the MCP session, the chat context and one image at a time are the only new in-memory state. Nothing SHALL grow without a bound.
3. EVERY new setting SHALL be validated at startup, naming the variable and never the value.
4. A failure in the Agent SHALL NOT stop the bot. The error handler SHALL answer with one short line.
5. THE schema change SHALL be idempotent, take a backup first, keep the schema version, and leave existing data untouched.

### Requirement 17: Compatibility and tests

#### Acceptance Criteria

1. EVERY Phase 1 to 3 command, button and screen SHALL keep working. Tests that assert old behavior changed on purpose SHALL be updated in the same task.
2. WITH no provider key, THE whole existing suite SHALL pass unchanged.
3. PURE logic (routing, loop limits, fallback choice, tool risk, argument validation, quiet marker, MCP reply parsing) SHALL have property tests with at least 100 examples.
4. EXTERNAL services (providers, MCP, Hindsight) SHALL be replaced by fakes (`httpx.MockTransport`) in tests. No test SHALL need the network.
5. THE whole test suite SHALL pass, apart from failures that already exist on `main` (four Windows file-system tests in `test_lms_docs.py` and `test_lms_materials.py`).
