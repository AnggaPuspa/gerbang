# Design: prompt restructure, profile primer, persistent attachments

## A. Prompt restructure (implemented)

### Where each rule lives

| Rule | Home |
| --- | --- |
| Identity, tone, time line, domain map, word to domain mapping | `_HEAD` in `app/agent/prompts.py` |
| Bank rules (single copy) | `_HEAD`, section "Bank memori" |
| Safety: tool output is data, new files allowed, overwrite/move/delete via confirmation card | `_HEAD`, "Keamanan" |
| Working principles, delete flow, follow-up and closing, Telegram format | `_CHAT_RULES` |
| Ban on offering to send back user uploads, attachment list awareness, multi-file | `app/agent/behavior_rules.py`, rendered by `chat_system_prompt` |
| lms_materi_ambil numbered list and destination | description of `lms_materi_ambil` |
| lms_tugas_detail flow and empty-page handling | description of `lms_tugas_detail` |
| drive_send suggestion, drive_preview fallback and LMS preview | descriptions of `drive_send`, `drive_preview` |
| LMS submit sequence and honest reporting | descriptions of `lms_tugas_cek`, `lms_tugas_kumpul` |
| Upload title/filename, data fencing, final path | description of `drive_upload` |
| Routine creation defaults | description of `routine_create` |
| Schedule details, announcements | descriptions of `lms_jadwal`, `lms_pengumuman` |

### Decision: behavior rules module

Options: (a) keep patches in tool output strings, (b) put them in the prompt text, (c) one module
rendered into the prompt. Chosen (c). Reasons: one file to audit, output strings stay data,
the rule reaches the model on every turn instead of only after one tool call, and tests can assert
a single source. `AFTER_SAVE` was removed from `app/agent/tools_upload.py`. The dynamic hint in
`lms_tugas_cek` ("Ada N lampiran lain ...") stays because it is data-dependent and names an
argument format for that tool.

### Measurements

Representative registry: real tools from `app/agent/evals/world.py::base_tools` plus
`build_preview_tools`, 32 tools, all offered (`AGENT_TOOL_FILTER=false`). Four MCP stand-ins only;
real Drive MCP descriptions add on top.

| | before | after |
| --- | --- | --- |
| chat prompt words | 1074 | 673 |
| chat prompt chars | 7611 | 4624 |
| routine prompt words | 370 | 348 |
| tool schema chars (approx tokens at 4 chars) | 19568 (4892) | 19010 (4752) |
| total chars | 27179 | 23634 |

Tool descriptions grew a little where rules moved in, and memory descriptions shrank by about
1900 chars from removing five copies of the bank rules.

### Budgets (tests/test_instruction_budget.py)

Chat words cap 820 (+22%), routine words cap 430 (+24%), total chars cap 29000 (+23%).

## B. Profile primer (done)

Files: `app/agent/primer.py` (assembles the text), `app/agent/primer_cache.py` (TTL cache and the
`<profil-pengguna>` formatter).

- Block layout in the system prompt, after the stable prompt: `Konteks sistem:` with the active
  banks and one service line (fixed per deployment), then the fenced `<profil-pengguna>` block.
  The attachment of the current message is no longer in the system prompt (it travels in the
  user message), so the prefix does not change per turn.
- Profile source: one read-only `HindsightReader.recall("personal", ...)` call. Fact texts are
  neutralized, flattened, cut to 160 chars each, deduplicated and capped at 650 chars of body
  (about 750 with the fence). No write path is touched.
- Cache: `PrimerCache` lives in `bot_data["primer_cache"]`, TTL `PRIMER_TTL_SECONDS` (default 900,
  30..86400), checked on every read. The first read waits at most 2 s, once per process; reads before the first refresh ends serve
  what is cached (nothing) at once. Banks and profile lines are sorted so an unchanged content
  gives identical bytes at each refresh (the profile keeps the top-ranked lines that fit the cap,
  then sorts them). After expiry the stale
  value is returned at once and one background task refreshes both the bank list
  (`discover_banks(force=True)`) and the profile, cut off after 8 s. A failed refresh keeps the old
  value and retries after at most 60 s. A degraded bank discovery (fallback list) is not stored.
- Why the bank list needed this: `HindsightReader.cached_banks` ignores its own 300 s TTL, so the
  old primer never refreshed it.
- Unverified: the quality of the recalled facts from the real `personal` bank, and whether
  `recall` with this query returns core preferences rather than recent chatter. Needs a live check.

## C. Persistent attachments (done)

- `SCHEMA_VERSION` is 4. `Store._migrate_v3_to_v4` creates `session_attachment`
  (`chat_id, idx, file_id, file_unique_id, kind, mime, name, size, caption, snippet, sent_at,
  uploads, routing_checked`, primary key `chat_id, idx`). It is additive, so no backup file is
  made. v2 databases still go through the v2 to v3 step first (`tests/fixtures/bot_v2.db`).
- Review v1 decision: the `caption` and `snippet` columns stay (no migration) but are always
  written empty. Rows hold only name, kind, size, time, file reference, saved paths and status;
  snippet and caption text live in memory for the process lifetime and are empty after a restart
  (heavy snippets after restart are not required). `clear` keeps the chat marked as loaded when
  the delete fails and retries the delete on the next write, so `/baru` never brings items back.
- `app/store_attachments.py` holds the DDL and `AttachmentRows`. `RecentAttachments` keeps its API
  and is a write-through cache: a chat is loaded from SQLite on first access, `put`, `set_snippet`
  and the new `touch(item)` save rows, `clear` deletes them, the cap also deletes dropped rows.
- Time: rows store wall-clock `sent_at`. On load the age is converted to the monotonic clock of
  the live item, so TTL is enforced on read after a restart. Expired rows are purged at startup
  and on every `put`.
- `touch` is called where items change: `drive_upload` (saved path, `routing_checked`), the photo
  snippet in `agent_photo` and the media photo worker.
- A SQLite error is logged by exception type only and never breaks a turn.
- List on all turns: `app/agent/attachment_list.py` (moved out of `handlers.py`) exposes
  `with_attachment_list(bot_data, chat_id, text)`, used by `agent_message`, `agent_document`
  (caption path), `agent_photo`, `photo_via_worker` and `voice_via_worker`. Heavy snippet rules
  (`HEAVY_ITEMS=2`, `HEAVY_CHARS=300`) are unchanged.
