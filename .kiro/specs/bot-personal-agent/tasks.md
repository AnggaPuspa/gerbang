# Implementation Plan: Personal AI Agent and Routine Engine

## Overview

Python 3.12 changes to the existing `gerbang-bot`. A new package `app/agent/` holds a provider client with fallback, a tool registry, a small MCP client, the tool loop and the Telegram handlers. Existing code is reused: the routine engine, the Hindsight reader, the capture service, the LMS store and the UI kit. Requirement numbers refer to `requirements.md` and property numbers to `design.md` in this spec.

Notes for the implementer:

- Add no Python dependency. Use `httpx` for providers and MCP. Do not add the `mcp` SDK, `openai`, `sqlalchemy` or any scheduler.
- Never log user text, model output, tool arguments, tool results, keys, tokens or URLs that hold a secret. Log exception type names, provider names, tool names and status codes only.
- User-facing strings are Indonesian constants in `app/agent/copy.py` (create it in task 1.1 and append with targeted edits; re-read before editing, other tasks append too).
- Every external service (providers, MCP, Hindsight) is faked in tests with `httpx.MockTransport` or a scripted double. No test uses the network.
- Several tasks append to shared files. Re-read a file before editing and use targeted edits. Prefer one new test file per task.
- When a change breaks an existing test on purpose (routing facts, routine kinds), update that test in the same task without weakening unrelated checks.
- Write each property test with the comment `# Feature: personal-agent, Property N: <text>`, at least 100 examples, restricted text alphabets, and close every `Store` in `try/finally`.
- Run long test commands with a large timeout and redirect output to a file. PowerShell reports Exit Code 1 for stderr warnings, so read the pytest summary line.
- Known failures that already exist on `main` and are not yours: `tests/test_lms_docs.py` (2) and `tests/test_lms_materials.py` (2).

## Tasks

- [x] 1. Foundations
  - [x] 1.1 Settings, agent config and copy
    - Add the settings of `design.md` to `Settings` in `app/config.py` (provider keys and models, limits, MCP settings, context settings, `ask`-style validation errors that name the variable and never the value). Add them to `.env.example` with short comments.
    - Create `app/agent/__init__.py`, `app/agent/config.py` (`AgentConfig` built from `Settings`, with `enabled` true when at least one provider has a key and a model, and a `providers()` list in the fixed order nim, gemini, groq) and `app/agent/copy.py` (Indonesian constants: busy, timeout, tool status lines, confirmation texts, button labels, quiet notice).
    - Test in `tests/test_config_agent.py`: defaults, ranges, invalid values, disabled when no key, Gemini key without model is disabled.
    - _Requirements: 1.2, 4.1, 4.2, 4.11, 16.3_
  - [x] 1.2 Implement `app/agent/limiter.py`
    - `RateLimiter(rpm, clock, sleep)` with a 60-second sliding window and `acquire(max_wait) -> bool`.
    - _Requirements: 4.9_
  - [x] 1.3 Write property test for the rate limiter
    - **Property 6: Rate limiter**
    - Test in `tests/test_agent_limiter.py` with a fake clock and sleep.
    - **Validates: Requirements 4.9**
  - [x] 1.4 Implement `app/agent/llm.py`
    - `Provider`, `ToolCall`, `LlmReply`, `LlmClient.complete`, `AgentUnavailable`, `AgentTimeout` exactly as in `design.md`: fixed provider order, per-provider cooldowns (429 with `retry-after`, 401 and 403), 202 and 5xx and timeout fallback, 400 and 422 next provider once, vision filter, NIM limiter with a 15-second wait cap, `chat_template_kwargs.enable_thinking` for NIM, no `name` in messages, `content: null` handling, `reasoning_content` dropped, keys never in logs.
    - Write example tests in `tests/test_agent_llm_examples.py` with `httpx.MockTransport` (request body shape, tool call parsing, each failure path, deadline).
    - _Requirements: 4.1 to 4.12, 3.6, 15.1_
  - [x] 1.5 Write property tests for the provider client
    - **Property 4: Provider fallback is correct**
    - **Property 5: Vision routing**
    - **Property 7: No message carries `name`, and secrets never leak**
    - Tests in `tests/test_agent_llm.py`.
    - **Validates: Requirements 3.6, 4.3 to 4.7, 4.10, 4.12, 13.2, 15.1**

- [x] 2. Tool registry
  - [x] 2.1 Implement `app/agent/tools.py`
    - `Risk`, `Tool`, `ToolContext` (bot_data, store, clock, bot, chat_id, mode), `ToolOutcome`, `PendingSpec`, `ToolRegistry` with `openai_tools(allow_destructive)`, `execute`, `run_confirmed`, the small argument validator, output cutting with the suffix `â€¦ [dipotong]`, timeouts, and error mapping. Destructive tools return a `confirm` outcome and never call their handler in `execute`.
    - Write example tests in `tests/test_agent_tools_examples.py`.
    - _Requirements: 3.3 to 3.5, 11.1, 11.3_
  - [x] 2.2 Write property tests for the registry
    - **Property 8: Argument validation**
    - **Property 9: Output is bounded**
    - Tests in `tests/test_agent_tools.py`.
    - **Validates: Requirements 3.4, 3.5**

- [x] 3. Storage, chat context and pending actions
  - [x] 3.1 Add the idempotent agent tables to `app/store.py`
    - In `Store._migrate`, run `CREATE TABLE IF NOT EXISTS agent_turn` and `agent_pending` as in `design.md` on every start. Keep `SCHEMA_VERSION` unchanged. Add `Store.agent_*` helpers only if they keep SQL out of `app/agent/`.
    - _Requirements: 2.5, 16.5_
  - [x] 3.2 Implement `app/agent/context.py` and `app/agent/pending.py`
    - `context.recent/append/reset/purge` and `pending.create/take/purge` with the limits of `design.md`. Call both purges from the existing housekeeping in `app/routines/engine.py` next to the other purges, guarded so an error does not stop the tick.
    - Example tests in `tests/test_agent_storage_examples.py` including a reopened database file.
    - _Requirements: 2.1 to 2.5, 11.2_
  - [x] 3.3 Write property tests for context and pending actions
    - **Property 15: Chat context**
    - **Property 11: Confirmation is one-time and enforced by code** (token part; the registry part is covered in task 7.2)
    - Tests in `tests/test_agent_storage.py`.
    - **Validates: Requirements 2.1 to 2.3, 11.2**

- [x] 4. MCP client
  - [x] 4.1 Implement `app/agent/mcp_client.py` and `app/agent/tools_mcp.py`
    - `McpClient` (initialize, session id, JSON and SSE reply parsing with a byte cap, 404 re-initialize and one retry, reconnect on network errors for read calls only, auth errors, `aclose`) and the wrapper that turns discovered tools into `Tool`s with the risk rule of `design.md`, the `mcp_` prefix, a 300-second cached list, a maximum of 30 tools, and a schema fix-up.
    - Example tests in `tests/test_agent_mcp_examples.py` with `httpx.MockTransport` (initialize flow, JSON reply, SSE reply with several events, 404 recovery, 401, oversized reply, stateless server without a session id).
    - _Requirements: 9.1 to 9.5, 9.7, 9.8_
  - [x] 4.2 Write property tests for MCP
    - **Property 10: Risk classification**
    - **Property 13: MCP session recovery**
    - Tests in `tests/test_agent_mcp.py`.
    - **Validates: Requirements 9.3, 9.4, 9.5**
  - [x] 4.3 Implement `scripts/mcp_probe.py`
    - A script (like `scripts/lms_probe.py`) that reads `MCP_SERVER_URL` and `MCP_AUTH_TOKEN` from the environment, connects, and prints the negotiated protocol version, whether a session id was assigned, the tool names with their hints and the computed risk. It never prints the token. Add `tests/test_mcp_probe.py` with a mock transport.
    - _Requirements: 9.6_

- [x] 5. Native tools
  - [x] 5.1 Memory tools
    - Add `HindsightReader.reflect(bank_id, query)` and a `HindsightWriter` (or a write method on a small class that reuses the reader's client, base URL and key) to `app/memory/hindsight.py` and create `app/agent/tools_memory.py` with `memory_banks`, `memory_recall`, `memory_reflect` and `memory_retain` as in `design.md` (append only, discovered banks only, content 1 to 4000 characters, tag `agent`).
    - Example tests in `tests/test_agent_tools_memory_examples.py` with a mock Hindsight transport.
    - _Requirements: 5.1 to 5.6_
  - [x] 5.2 LMS tools
    - Create `app/agent/tools_lms.py` with `lms_jadwal`, `lms_tugas`, `lms_materi` and `lms_status` reading the LMS store through the existing view helpers, with absolute WITA dates and the disabled and empty explanations.
    - Example tests in `tests/test_agent_tools_lms_examples.py` using the LMS test helpers.
    - _Requirements: 6.1 to 6.4_
  - [x] 5.3 Note tool
    - Create `app/agent/tools_notes.py` with `note_save` through `CaptureService.save_text`. Add the source `agent` to the front matter without changing the other kinds (extend `app/capture/writer.py` or `app/capture/notes.py` minimally and keep existing tests green).
    - Example tests in `tests/test_agent_tools_notes_examples.py`.
    - _Requirements: 7.1, 7.2_
  - [x] 5.4 Write property test for memory retain
    - **Property 17: Retain only to known banks**
    - Test in `tests/test_agent_tools_memory.py`.
    - **Validates: Requirements 5.2, 5.3**

- [x] 6. Routine kind `agent`
  - [x] 6.1 Support the kind in storage, model, repo and UI
    - Add `RoutineKind.AGENT = "agent"`, extend `Literal` types and `validate_routine` (purpose 1 to 1000 characters, scope `none`), add `Store._allow_routine_kind("agent")` by generalizing the existing idempotent `lms` widening (backup `bot.db.pre-agent.bak`, one transaction, no version bump), and support the kind in `app/routines/ui.py` (label `Agent`, edit fields Jadwal, Prompt, Nama) and `app/routines/handlers.py` (edit prompt, card, list).
    - Update the routine tests and the migration tests that list the allowed kinds, keeping the old behavior covered.
    - _Requirements: 14.1, 14.7, 16.5_
  - [x] 6.2 Write property test for the kind and migration
    - Extend `tests/test_routine_model.py` (Property 19 oracle accepts `agent` like `reminder`) and add `tests/test_agent_routine_kind.py`: the widening runs once, keeps every row, is idempotent, and rolls back on failure with the backup present.
    - **Validates: Requirements 14.1, 16.5**

- [x] 7. The agent loop
  - [x] 7.1 Implement `app/agent/prompts.py` and `app/agent/runner.py`
    - System prompts for chat and routine mode (Indonesian, casual and short, WITA time, bank rules, injection rule, tool use rules, quiet marker rule for routine mode), `AgentRequest`, `AgentResult`, `AgentRunner.run` with the loop of `design.md` (limits, one result per call, summary call, pending action, routine mode without destructive tools), and `is_quiet_reply` / `QUIET`.
    - Example tests in `tests/test_agent_runner_examples.py` with a scripted `LlmClient` double (plain answer, one tool, several tools, combined LMS plus file plus retain request, limits, provider failure, pending action, image part in the message).
    - _Requirements: 3.1 to 3.9, 10.1, 10.2, 11.1, 11.5, 13.1, 14.2, 14.3_
  - [x] 7.2 Write property tests for the loop
    - **Property 2: Loop limits hold**
    - **Property 3: Every tool call gets exactly one result**
    - **Property 11: Confirmation is one-time and enforced by code** (registry part)
    - **Property 12: Routine mode never runs destructive tools**
    - **Property 14: Quiet marker**
    - Tests in `tests/test_agent_runner.py`.
    - **Validates: Requirements 3.2, 3.4, 10.2, 11.1, 11.5, 14.3, 14.4**
  - [x] 7.3 Routine tools
    - Create `app/agent/tools_routines.py` with the `routine_*` tools of `design.md` using `RoutineRepo`, `RoutineEngine`, `RoutineRunner` and `validate_routine`, structured schedule arguments, readable validation errors, WITA default and the 20 routine limit. `routine_delete` is destructive.
    - Example tests in `tests/test_agent_tools_routines_examples.py` (create daily, weekly, once, reminder kind, update, pause, resume, run now, delete needs confirmation, past time error).
    - _Requirements: 8.1 to 8.7_
  - [x] 7.4 Write property test for routine tool validation
    - **Property 16: Routine tool validation**
    - Test in `tests/test_agent_tools_routines.py`.
    - **Validates: Requirements 8.2, 8.6**

- [x] 8. Routing and routine runner
  - [x] 8.1 Route free text and photos to the Agent
    - Add `Route.AGENT` and `MessageFacts.agent_enabled` (default false) to `app/routing.py` with the rules of `design.md`. In `app/dispatch.py` set `agent_enabled` in `build_facts` from `bot_data.get("agent") is not None` and hand `Route.AGENT` to `app.agent.handlers` (lazy import).
    - Update `tests/test_routing.py` (reference implementation, strategies, exhaustive product) and `tests/test_dispatch.py` so the existing properties cover the new fact and value.
    - _Requirements: 1.1 to 1.7, 13.1, 13.5_
  - [x] 8.2 Write property test for routing
    - **Property 1: Routing stays total and deterministic with the Agent**
    - Extend `tests/test_routing.py`: with `agent_enabled` false every route equals the pre-Agent route.
    - **Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.7**
  - [x] 8.3 Implement `_run_agent` in `app/routines/runner.py`
    - Build the request in routine mode, run it with `AGENT_ROUTINE_MAX_STEPS` and `AGENT_ROUTINE_TIMEOUT_SECONDS`, send the answer unless quiet, record `ok` (detail `quiet` when silent) or `failed` with one short notice, and make manual runs show `Tidak ada yang perlu dilaporkan.` when quiet. Add the kind to `_run_kind`.
    - Example tests in `tests/test_agent_routine_run.py` with a scripted runner: normal send, quiet, provider failure, manual run, exactly-once across a restart using the existing engine harness.
    - _Requirements: 14.1 to 14.6, 14.8_

- [x] 9. Telegram handlers
  - [x] 9.1 Implement `app/agent/handlers.py`
    - `agent_message`, `agent_photo`, `/baru`, the `ag:` callbacks (`y`, `n`, `s`, `new`, `lms`, `rt`), the typing task, status lines through `DraftStreamer`, answer sending with `prepare_html_chunks` and `send_html_reply`, buttons built with `app/ui/kit.py` (one primary per screen), the pending action message with `Batal` left and `Ya, lanjut` right, and the error and busy messages. Use the per-chat lock from `app/dispatch.py`.
    - Example tests in `tests/test_agent_handlers_examples.py` with fakes: text answer with buttons, image answer, confirmation yes and no and expired, save to memory, new chat, busy message, long answer splitting, stale button.
    - _Requirements: 2.4, 3.9, 11.1 to 11.6, 12.1 to 12.4, 13.1 to 13.4_
  - [x] 9.2 Home card button
    - Add `ðŸ†• Obrolan Baru` to the home card in `app/ui/home.py` (callback `ag:new`) and keep the keyboard rules. Update `tests/test_ui_home.py` and `tests/test_ui_home_examples.py`.
    - _Requirements: 12.5_
  - [x] 9.3 Write property test for handler keyboards
    - Extend the style and layout test (`tests/test_ui_styles.py` pattern): every agent keyboard passes `assert_keyboard_ok`, has at most one primary button and callback data of at most 64 bytes with a real token. Place it in `tests/test_agent_handlers.py`.
    - **Validates: Requirements 12.3, 11.1**

- [x] 10. Wiring, documentation and integration
  - [x] 10.1 Wire everything in `app/main.py`
    - Build `AgentConfig`, `LlmClient`, `McpClient` (when configured), the tool registry (native plus MCP), `AgentRunner`, store it in `bot_data["agent"]` only when enabled, register `/baru` and the `ag:` callbacks, close the clients in `post_shutdown`, and give `RoutineRunner` access to the agent. Keep the allowlist gate in front of everything.
    - _Requirements: 1.2, 9.1, 16.4_
  - [x] 10.2 Update README and `.env.example`
    - Document the Agent, providers and fallback, the settings, the tools, confirmation rules, agent routines with examples, the quiet marker, `MCP_SERVER_URL`, the probe script, the routing change (free text goes to the Agent, how to save notes), limits and the manual checklist: probe the MCP server, a combined LMS plus file plus memory request, an image, a quiet routine, a routine across a restart, provider fallback by setting a bad NIM key, memory use with `docker stats`.
    - _Requirements: 17.1_
  - [x] 10.3 Write integration tests for the full wiring
    - Build the real application with a fake token and feed real `Update` objects through `process_update`, with fake providers and a fake MCP server: free text answered with context, a multi-tool request, an image, a destructive MCP tool with Ya and Batal, a routine created in chat and listed in `/menu` then Rutinitas, run now, pause, delete with confirmation, a quiet agent routine that sends nothing, a restart that keeps the routine and fires a due one once, provider fallback, all providers failing, the Agent off when no key is set (old behavior), a non-allowlisted user dropped.
    - Test in `tests/test_agent_integration.py`.
    - _Requirements: 1.1, 1.2, 1.6, 14.7, 17.2_
  - [x] 10.4 Update the superseded tests
    - Run the full suite, update expectations that changed on purpose, fix real bugs minimally and report them.
    - _Requirements: 17.1, 17.5_

- [x] 11. Final checkpoint
  - Run the full test suite, confirm only the four known failures remain, and list the manual checks that remain for the VPS. Ask the user if questions arise.

## Notes

- Checkpoint 11 has no sub-tasks and runs after all the others.
- Manual checks that need real services (a real NIM call, the real MCP server probe, a real photo, `docker stats`) are listed in task 10.2 and cannot be automated.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1", "1.2", "2.1", "3.1"] },
    { "id": 1, "tasks": ["1.3", "1.4", "2.2", "3.2", "4.1"] },
    { "id": 2, "tasks": ["1.5", "3.3", "4.2", "4.3", "5.1", "5.2", "5.3", "6.1"] },
    { "id": 3, "tasks": ["5.4", "6.2", "7.1", "7.3"] },
    { "id": 4, "tasks": ["7.2", "7.4", "8.1", "8.3"] },
    { "id": 5, "tasks": ["8.2", "9.1"] },
    { "id": 6, "tasks": ["9.2", "9.3", "10.1"] },
    { "id": 7, "tasks": ["10.2", "10.3", "10.4"] },
    { "id": 8, "tasks": ["11"] }
  ]
}
```
