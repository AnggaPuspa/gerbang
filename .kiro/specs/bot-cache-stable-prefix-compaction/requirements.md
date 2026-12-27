# Requirements: cache-stable prefix and session compaction (Part 3, P2)

## Goal
Keep the start of every model request byte-identical between turns so provider prefix caches
can be reused, put everything that changes per turn at the end, and keep session memory
across the 8-pair history window with a deterministic summary.

## Requirements

### R1. Static system message
- R1.1 The system prompt text (chat and routine) holds no time, date, attachment list or service status.
- R1.2 Two turns minutes apart produce an identical system message and an identical serialized tool list, byte for byte, as long as the profile primer cache has not refreshed.
- R1.3 The primer (banks and `<profil-pengguna>` block) stays in the system message. It changes only when `PrimerCache` refreshes after `PRIMER_TTL_SECONDS`.

### R2. Dynamic tail
- R2.1 The current time as `Sekarang: <weekday>, <d month yyyy>, HH:MM WITA.` and one service status line (LMS, Drive tool count, drive_send, drive_upload) are appended to the end of the first user message of the turn.
- R2.2 The attachment list already travels in the user request text and stays there.
- R2.3 The tail is added once per turn. It is not repeated inside agent loop iterations and earlier messages are never rewritten.
- R2.4 The tail is never stored in the chat context. Stored user rows stay the raw user text.
- R2.5 Relative dates ("hari ini", "besok", "lusa") and deadline reminders still resolve, because the model reads the weekday and date in the tail. The system prompt tells it to compute them from "Info saat ini".
- R2.6 Routine mode (no user turn) gets the same tail on its instruction message, so routines know the time.
- R2.7 The vision message keeps its content list (text part, image part); the tail goes into the text part.

### R3. Deterministic tools
- R3.1 `ToolRegistry.openai_tools` returns tools sorted by name, so late MCP registration does not reorder the list.

### R4. Constraints
- `AGENT_TOOL_FILTER=false` for the primary NIM provider and `enable_thinking` are unchanged.
- No secrets, message bodies or file contents are logged. No new dependencies.

### R5. Session summary compaction
- R5.1 A SQLite `session_summary` row with TTL `SESSION_SUMMARY_TTL_HOURS` (default 72).
- R5.2 Deterministic builder from `Jejak aksi` lines and user text: paths, task names and ids, plan ids, decisions, explicit preferences ("mulai sekarang", "selalu", "jangan"). Deduplicated, newest first, at most 1200 characters, idempotent incremental merge.
- R5.3 Compaction runs before rows are dropped by the 8-pair window or the 40-row cap and before idle clearing.
- R5.5 Idle: rows past the idle limit are folded before they stop being returned; the summary lives on for its own TTL, enforced on read.
- R5.4 Presented as a fenced `Ringkasan sesi` data block. `/baru` deletes it. Only names, paths, ids and decisions are stored, never bodies, secrets or URLs.

### R6. Continuity evals
Two files saved then LMS submit next turn; confirmation, Batal, revision; failed turn after a successful write then retry; attachment list after restart; recall of an early path after more than 8 turns; clean after `/baru`.

## Sources
Fetched and read for this spec:
- Manus, "Context Engineering for AI Agents: Lessons from Building Manus" (https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus): keep the prompt prefix stable (a timestamp at the start of the system prompt kills the hit rate), append-only context, deterministic serialization, avoid changing tools mid-iteration.
- OpenAI, "Prompt caching" (https://developers.openai.com/api/docs/guides/prompt-caching): caching reuses a matching prefix; changes to tools (names, descriptions, schemas, ordering) before a breakpoint stop reuse after that point; the whole rendered prefix must match.
- Anthropic, "Prompt caching" (https://platform.claude.com/docs/en/build-with-claude/prompt-caching): caching resumes from prefixes; the fetched excerpt only covered the introduction and the automatic and explicit breakpoint modes, so no claim here relies on its TTL or pricing details. The original `docs.anthropic.com` URL redirects to this page.

Not fetched: LangChain and Letta memory docs (no claim here relies on them). The three above were fetched without failure, but only excerpts were read (selective mode), not the full pages.
