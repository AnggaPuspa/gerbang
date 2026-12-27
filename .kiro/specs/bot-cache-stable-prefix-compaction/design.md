# Design: cache-stable prefix and session compaction

## Request layout
```
[0] system   = static prompt (prompts.py) + "\n\n" + primer (banks, <profil-pengguna>)
tools        = ToolRegistry.openai_tools(), sorted by name
[1..n] history rows (raw text, from chat_context.recent)
[last] user  = request text (+ attachment list) + dynamic tail
```
The stable prefix is `tools` + `[0]` (provider order varies, both are before history). Messages added by the agent loop (assistant tool_calls, tool results, guard correction) are appended after the user message, so each iteration extends the previous request as a prefix.

## Static prompt
`chat_system_prompt()` and `routine_system_prompt(max_downloads)` take no time argument. The "Sekarang" line was removed from `_HEAD`. A rule in the prompt points the model to "Info saat ini" for the date and says to compute "hari ini", "besok", "lusa", "minggu depan" from it.

## Primer position
The primer stays appended to the system message. Decision: it is stable until `PrimerCache` refreshes (TTL 900 s by default, stale-while-refresh), so the system message changes at most once per TTL, and only when the personal bank profile or bank list actually changed. A separate system message was rejected: some providers accept only one system message at the start, and it would not make the prefix more stable. Cache implication: the prefix cache is rebuilt after a primer change, which is rare and intended.
The service status line moved out of the primer (the Drive tool count changes when MCP reconnects) into the tail. `build_primer(bot_data)` no longer takes the registry.

## Dynamic tail (`app/agent/tail.py`)
`build_tail(now, bot_data, registry)` returns `"\n\n[Info saat ini]\nSekarang: Senin, 5 Januari 2026, 08:30 WITA.\nLayanan: ..."`. `AgentRunner._run` builds it once and `_user_message` appends it to the text of the first user message (to the text part for vision messages). The handlers store `context_user_text` (raw), and the runner returns no tail to them, so nothing is persisted. The tail is trusted system text, not user data.
`shrink_request` keeps the last user message (capped at 2000 characters); a very long user text could lose its tail on that one fallback retry. The shrink path never changes the stable prefix of the primary provider.

## Provider adapters
`llm._clean_messages` copies messages in order and only drops a top-level `name`, so the list content of vision messages and tool-call sequences pass unchanged.

## Routines
Routine runs have no history. The routine instruction is the first user message and gets the same tail, so the time is known. The routine system prompt is also byte-stable.

## Deterministic tools
Sorted by name in `openai_tools`. Filtering by group keeps the same sorted order. The filtered and unfiltered lists differ, so enabling `AGENT_TOOL_FILTER` still changes the tools between some turns; the primary NIM provider keeps `AGENT_TOOL_FILTER=false`.

## Session summary
**Storage.** Table `session_summary` (one row, because `agent_turn` has no chat id): `body`, `folded_id`, `updated_at` (wall clock). Schema version 5, additive migration `_migrate_v4_to_v5`.

**Extractor** (`session_summary.py`, no model call). From assistant rows it reads the `Jejak aksi` lines: `path=`, `hasil=`, `tugas=`, `plan=` values become `berkas:`, `tugas:` and `plan:` items; cancelled, failed and cut statuses (and approved actions) become `keputusan:` items. From user rows only lines starting with "mulai sekarang", "selalu" or "jangan" become `preferensi:` items. Every value goes through `redact_preview_urls`, URL removal, `neutralize` and a secret pattern check (an item that looks like a token is dropped), and is cut to 140 characters. Rows with a guard note are skipped. Message bodies are never stored.

**Merge.** Fresh items (newest first) go before the previous ones, duplicates are removed, and the list stops at 1200 characters. Merging the same rows twice gives the same list.

**When rows are folded** (`compaction.py`). Folded rows always form a prefix of the table, so one cursor `folded_id` is enough. `chat_context.recent` folds rows outside the active window (2 x turns) or older than the idle limit before reading. `append`, `append_user` and `purge` do not know the configured window, so they fold only rows that are about to be lost: past the 40-row cap or older than the 7-day purge. This keeps `AGENT_CONTEXT_TURNS` and `AGENT_CONTEXT_IDLE_HOURS` the single owner of the window (any value 0 to 20 behaves the same; with 0 nothing is sent and nothing is folded by window). Rows older than the summary TTL are skipped while folding, so an expired summary is not rebuilt from old rows. Failures are logged by exception type name only and never break a turn.

**TTL and deletion.** Enforced on read (`SESSION_SUMMARY_TTL_HOURS`, 1-720, default 72). The TTL is per item: each stored line is `<unix seconds>|<kind: value>` with the time of the chat row it came from, and items older than the TTL are dropped on read and on merge, so an active chat cannot keep an old item alive. Lines without a time take `updated_at`. The write path keeps items up to the 720 hour maximum, the read applies the configured TTL. The purge path drops summaries older than 720 hours. `chat_context.reset` (`/baru` and `ag:new`) deletes rows and summary.

**Position and cache.** The summary is the first history message pair: a user message `[Ringkasan sesi]` with the fenced block `<ringkasan-sesi>` plus a fixed assistant acknowledgement, so roles keep alternating on every provider. It sits after the system message and tools, which stay byte-identical, so it never touches the stable prefix. It changes only when a fold adds items. The history window slides every turn once it is full, so the cache beyond the system message and tools was never stable there. Routine mode does not read history and never gets it. `tools_upload._topic_texts` reads history without the summary.

**Known limit.** Compaction uses the default window of 8 pairs when appending; with a larger `AGENT_CONTEXT_TURNS` a few rows can appear both raw and in the summary, which only repeats items the merge already deduplicates.
