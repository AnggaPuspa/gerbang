# Personal agent

The personal agent is an AI assistant inside the same bot. You write free text, it decides which tools to use (memory, LMS, notes, routines, Drive files), calls them and answers in Indonesian. It reads your Hindsight banks, your LMS data and your Drive files, and it can create routines. It is optional.

**Enabled only with a provider key and model.** The agent is on when at least one provider has both an API key and a model (NVIDIA NIM has a default model, so its key is enough). With no key everything works as before, and the bot logs `Agent disabled: no provider key and model` at startup. To turn the agent off, empty `NVIDIA_API_KEY`, `GEMINI_API_KEY` and `GROQ_API_KEY` and restart.

## Providers and fallback

**Coolify variables for this feature** (all optional): `AGENT_PROVIDER_ORDER`, `AGENT_NIM_TIMEOUT_SECONDS`, `AGENT_FALLBACK_TIMEOUT_SECONDS`, `AGENT_OPENROUTER_MODEL`, `DEEPSEEK_API_KEY`, `DEEPSEEK_MODEL`, `DEEPSEEK_BASE_URL`. Add them in the Coolify environment and redeploy; no compose change is needed.

**Manual check after deploy.** (1) With only `GROQ_API_KEY` and `GROQ_MODEL` set, send a message and confirm an answer. (2) Set a wrong `NVIDIA_API_KEY` and confirm the bot still answers through the next provider with a key. (3) Ask the bot to upload a file to the Drive, force a failure right after (for example by emptying all provider keys mid-turn in a test bot), then send "coba ulang" and confirm it says the file is already saved. (4) Check the logs: no keys, no `Authorization` header, no message text.

Providers are tried in the order of `AGENT_PROVIDER_ORDER` (default `nim,openrouter,deepseek,gemini,groq`). All of them use the OpenAI-compatible `/chat/completions` API. A provider without a key and a model is skipped, so the default order works with any subset of keys.

| Order | Provider | Default URL | Default model | Reads images |
|---|---|---|---|---|
| 1 | NVIDIA NIM | `https://integrate.api.nvidia.com/v1` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | yes |
| 2 | OpenRouter | `OPENROUTER_BASE_URL` | none, set `AGENT_OPENROUTER_MODEL` (key from `OPENROUTER_API_KEYS`, first key) | no |
| 3 | DeepSeek | `https://api.deepseek.com` | none, set `DEEPSEEK_MODEL` | no |
| 4 | Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | none, set `GEMINI_MODEL` | yes |
| 5 | Groq | `https://api.groq.com/openai/v1` | none, set `GROQ_MODEL` | only with `GROQ_VISION=true` |

Model names are not hardcoded for the new providers. Pick one from the provider's own model list ([OpenRouter](https://openrouter.ai/models), [DeepSeek API docs](https://api-docs.deepseek.com/), [NVIDIA API catalog](https://docs.api.nvidia.com/nim/reference/llm-apis)) and set it in the environment.

The next provider is tried when the current one:

- times out or has a network error (NIM waits at most `AGENT_NIM_TIMEOUT_SECONDS`, default 120, because its thinking model can take long to start answering; every other provider waits at most `AGENT_FALLBACK_TIMEOUT_SECONDS`, default 45. Both are read timeouts and are cut shorter when the request deadline is closer)
- answers HTTP 429. That provider is skipped for the `Retry-After` time (default 60 seconds, limited to 1-300 seconds)
- answers 5xx (no cooldown)
- answers 401 or 403. That provider is skipped for `AGENT_AUTH_COOLDOWN_SECONDS` (default 900)
- answers 202 or any other status that is not 200
- answers 200 with an empty or malformed reply (no text and no tool call)

A request with an image only uses providers that read images. If every provider fails, the bot replies `AI lagi penuh, coba lagi sebentar ya.` (for a photo: `Aku belum bisa membaca gambar sekarang, coba lagi nanti ya.`). If the whole request runs past `AGENT_TIMEOUT_SECONDS`, it replies that it took too long.

**Smaller retry on size errors.** When a fallback answers HTTP 413 or a size/token error, the bot retries that provider once with a shorter copy of the request (long texts and tool results capped, tool descriptions shortened, images dropped). NIM, the primary provider, is never shrunk.

**Failed turn after a successful action.** If a turn fails after a write tool succeeded (for example a file was already saved to the Drive), the chat context keeps one short row, `Aksi berhasil sebelum gagal: <hasil>`, and the failure message gets one extra line, `Catatan: tadi sudah berhasil, <hasil>`. A following "coba ulang" turn therefore knows the file is already there and does not repeat or misreport the action. The row holds only tool result lines (no preview links, no model text). Nothing is stored when no write succeeded.

**NIM rate limit.** The bot limits itself to `AGENT_RPM_LIMIT` NIM requests per minute (default 20, sliding 60-second window; every model call of a tool loop counts). The NIM free tier allows 40 per minute, and Hindsight uses the same quota, so the default leaves room. When no slot is free within 15 seconds, that call skips NIM and goes to the next provider.

**Thinking** is off by default. `AGENT_THINKING=true` sends `chat_template_kwargs.enable_thinking` to NIM only.

## How messages reach the agent

When the agent is on, free text no longer becomes a note by default.

- **Goes to the agent:** plain text, even while an `/ask` conversation is open, and photos or image files (JPG, PNG, WebP, up to `CAPTURE_IMAGE_MAX_BYTES`). The Media Perception Worker reads the photo and the agent answers from its text. The image is not stored.
- **Still saved as a note:** `/catat <isi>`, the **📝 Simpan ke Memori** button under an answer (saves that answer as a note with `source: agent`), forwards, messages that contain only URLs, voice notes and audio, and any reply to another message. Replying to an `/ask` answer is still a follow-up.
- **Photos:** the answer has a **💾 Simpan ke Second Brain** button. Tap it to save the answer (not the image) as a note. A caption becomes the question. A photo with no caption gets "what is in this image".
- **Status lines** (`🧠 Berpikir…`, `🔎 Cari di memori…`, `🎓 Cek LMS…`, `🗂 Cari file…`, `⏰ Atur rutinitas…`) show while it works, when `ASK_STREAMING_ENABLED` is on and drafts are available in your private chat. The final answer arrives as one message. It is not streamed token by token.
- **Turn it off:** remove the provider keys (see above). Free text is then saved as a note again.

## Tools

The agent only acts through tools. Tool arguments are validated by code before anything runs.

| Tool | What it does | Risk |
|---|---|---|
| `memory_banks` | Lists the Hindsight banks | read |
| `memory_recall` | Searches facts (at most 12), in one bank or all banks | read |
| `memory_reflect` | Asks Hindsight to reason over one bank (slower than recall) | read |
| `memory_retain` | Appends one fact (1-4000 characters, optional context) to an existing bank, tagged `agent`. Never replaces a document | write |
| `lms_jadwal`, `lms_tugas`, `lms_materi`, `lms_status` | Reads the local LMS data (no sync): schedule, pending assignments, materials, sync status | read |
| `lms_tugas_detail` | Reads the full instructions, status and attachments of ONE assignment live from the LMS (numbered list when several match). Saves attachments to the Drive only with `simpan_ke_drive=true` | read, write when saving |
| `note_save` | Saves text (1-4000 characters) as a note in `notes/` with `source: agent`. It appears in `/last` and `/undo` | write |
| `routine_list` | Lists routines | read |
| `routine_create`, `routine_update`, `routine_pause`, `routine_resume`, `routine_run_now` | Manages routines | write |
| `routine_delete` | Deletes a routine | destructive |
| `mcp_*` | Tools of gerbang-drive (files, Drive), see MCP tools | read or destructive |

**Bank rules** (also in the agent's prompt): global profile and preferences go to bank `personal`. Project and course details go to the project bank (`courses`, `app-alpha`, `wiki-beta`, `quiz-gamma`, `drive-hindsight-bridge`). Raw notes go to `notes`. `memory_retain` only accepts a bank that already exists.

**Destructive tools need confirmation.** `routine_delete` and every MCP tool that is not marked read-only by the server (see MCP tools) never run directly. The bot shows a message `Konfirmasi dulu ya:` with a summary and two buttons, **Batal** and **Ya, lanjut**. The action is stored with a single-use token that is valid for 10 minutes (at most 5 pending actions, the oldest is dropped). Tapping **Ya, lanjut** runs it once. **Batal**, a second tap or a late tap does not run it (`Konfirmasi sudah kedaluwarsa, minta lagi ya.`). The model cannot confirm for itself, the check is in the code and not in the prompt.

**Result of a confirmed action.** After **Ya, lanjut** the card is edited into one short Indonesian sentence built in code (`app/agent/confirm_format.py`, no extra LLM call), never raw JSON: for example "Selesai, file `a/b.jpg` (79 KB) sudah dihapus dari Drive.", "Selesai, `a` sudah dipindahkan ke `b`." (or "diganti namanya menjadi" for a rename in the same folder), "file ... sudah dibuat/diperbarui di Drive", "teks sudah ditambahkan", "folder ... sudah dibuat". Unknown JSON becomes a short bullet list, human sentences from other tools stay as they are, and errors become a friendly reason ("dilindungi", "tidak kosong", "sudah ada", "tidak ditemukan", "read-only", ...). A successful `mcp_write_file` or `mcp_move_path` of a previewable file also gets the **Buka** button (best effort, `PREVIEW_BUTTON_ENABLED`; not for deletes or folders). A one-line summary of the result (never a preview link) is stored in the chat context, so follow-ups like "hapus sekalian foldernya" know the path.

Write tools (`memory_retain`, `note_save`, routine create, update, pause, resume and run now) run without a confirmation, as you asked for them in chat.

## Agent routines

A routine of kind `agent` runs a prompt through the agent on a schedule. Create it by chatting, or from `/menu` -> ⏰ Rutinitas. Examples:

- `Tiap pagi jam 07.30 WITA cek tugas LMS yang deadline dalam 3 hari, kalau kosong diam saja.`
- `Tiap Minggu jam 20.00 WITA rangkum catatan Second Brain minggu ini.`
- `Ingetin aku besok jam 09.00 WITA kirim laporan.` (created as a `reminder`: it sends your text at that time, with no model call)

How they behave:

- **Schedule:** once, daily or weekly. The default timezone is WITA (`Asia/Makassar`). At most 20 routines exist. Routines are stored in `bot.db`, so they persist across restarts and redeploys, and the missed-run rules of Routines above apply.
- **Routine mode:** no chat context, no questions back, and destructive tools are not offered. Limits are `AGENT_ROUTINE_MAX_STEPS` and `AGENT_ROUTINE_TIMEOUT_SECONDS`. Write tools such as `note_save` and `memory_retain` are available, so write the prompt with that in mind.
- **Quiet marker:** the routine prompt tells the model to answer exactly `[[DIAM]]` when there is nothing to report. A scheduled run then sends nothing (an empty reply counts as quiet too). A manual run sends `Tidak ada yang perlu dilaporkan.`
- **Output:** the answer is sent to your chat under the routine name. If the run fails, the run is recorded as failed and you get a failure notice.
- **Manage:** ask in chat (for example "pause rutinitas 3", "jalankan sekarang", "hapus rutinitas 3"), or use `/routine` or `/menu` -> ⏰ Rutinitas. Run now does not change the schedule. Deleting asks **Batal** / **Ya, lanjut** in chat, and the usual delete confirmation in the routine list.

## Chat context

The agent remembers the last exchanges so you can say "yang tadi". `AGENT_CONTEXT_TURNS` question/answer pairs (default 8) are sent with each request, and messages older than `AGENT_CONTEXT_IDLE_HOURS` (default 12) are left out, so a conversation resets after a long idle time. Each stored message is shortened to 1500 characters by keeping its start and its end (with ` […] ` in between), so the closing offer of a long answer is not lost, and only the newest 40 rows are kept in `bot.db`. `AGENT_CONTEXT_TURNS=0` sends no history. A photo turn is stored as `[gambar]` plus the caption, never the image.

**Short follow-ups.** A short approval ("oke", "boleh", "gas", "lanjut", "iya") is treated as a yes to the offer in the previous answer: the agent does it right away instead of asking again or showing a numbered menu. If the offer had several options it does the most relevant one and says its assumption in one sentence. It asks back only when there is no dominant reading and a wrong pick is hard to undo. Closing offers are at most one yes/no step, and numbered lists are only for real choices from tool results. An approval word never skips a confirmation card (delete, overwrite, move, LMS submit).

**Session action trace.** When a turn runs tools, the stored answer ends with a block `Jejak aksi:` listing each tool, a reusable reference (Drive path, `from->to`, plan id, task, bank, top 3 search paths) and a status (`berhasil`, `gagal`, `menunggu_konfirmasi`, `dibatalkan`, `diputus`). It is built from tool names, arguments and results only, has no URLs or raw output, holds at most 8 short lines, and is never shortened. It is also stored when the turn stops at a confirmation card (with the original request), after Setuju or Batal, and when an error ends the turn after tools ran. Design: `.kiro/specs/session-trace-memory/`.

**Cache-stable prefix.** The system prompt and the tool list are identical between turns (tools are sorted by name; the profile primer changes only when its `PRIMER_TTL_SECONDS` cache refreshes), so provider prefix caches can be reused. What changes per turn goes to the end of the current user message in a block `[Info saat ini]`: the time (`Sekarang: Senin, 5 Januari 2026, 08:30 WITA.`, so "besok" and deadlines resolve) and one service status line. The attachment list is already at the end of the message. The tail is added once per turn, also for routines and photo turns, and is never stored in the chat context. Design and sources: `.kiro/specs/cache-stable-prefix-compaction/`. Session summary compaction from the same spec is not built yet.

**Session summary.** Turns that leave the active window, pass the idle limit or are about to be trimmed or purged are folded, in code and without a model call, into a summary of at most 1200 characters: Drive paths, task names, plan ids, decisions (confirmed, cancelled, failed actions) and short standing preferences (lines starting "mulai sekarang", "selalu" or "jangan"). Never message bodies, URLs or tokens. It is sent as a fenced `Ringkasan sesi` data block at the start of the history, so a path from the beginning of a long chat can still be found. Each item expires `SESSION_SUMMARY_TTL_HOURS` (default 72, 1-720) after the chat row it came from, so an active chat does not keep old items alive. Writing a turn folds only rows about to be lost (past 40 rows or 7 days); the window follows `AGENT_CONTEXT_TURNS` and `AGENT_CONTEXT_IDLE_HOURS`. Routines do not get it.

To start fresh, send `/baru` or tap **🆕 Obrolan Baru** (under an answer, and on the `/menu` home card); this also deletes the session summary. Routines never use the chat context.

## Limits

| Limit | Default | Variable |
|---|---|---|
| Model calls (steps) per request | 6 (max 12) | `AGENT_MAX_STEPS` |
| Tool calls per request | 8 (max 20) | `AGENT_MAX_TOOL_CALLS` |
| Time per request | 90 s (10-300) | `AGENT_TIMEOUT_SECONDS` |
| Time per tool call | 20 s (2-120) | `AGENT_TOOL_TIMEOUT_SECONDS` |
| Tool result size | 6000 characters (500-20000), cut with `… [dipotong]` | `AGENT_TOOL_OUTPUT_CHARS` |
| Routine steps / time | 6 (max 12) / 120 s (10-600) | `AGENT_ROUTINE_MAX_STEPS`, `AGENT_ROUTINE_TIMEOUT_SECONDS` |

When a request hits the step, tool or time limit, the agent asks the model once for a short summary of what it has (up to 15 more seconds), says which limit was reached and suggests splitting the request.

## MCP tools (Drive files)

Set `MCP_SERVER_URL` to the MCP endpoint of gerbang-drive to give the agent file abilities. Inside the compose network use the container name, for example `http://drive-mcp:8000/mcp` (check the name with `docker ps`, see Host preparation step 4). Empty disables MCP tools and the rest of the agent works. If the server wants a bearer token, set `MCP_AUTH_TOKEN` (secret).

- **Protocol:** MCP over Streamable HTTP (JSON-RPC 2.0), replies as JSON or as an event stream. The bot sends protocol version `2025-06-18` and uses the version the server answers with. It keeps the session id the server assigns. When a request returns 404 while it holds a session id, the bot starts a new session once and repeats the request.
- **Discovery:** tools are read at startup, then refreshed in the background when you send a message and the last successful read is older than `MCP_TOOLS_TTL_SECONDS` (default 300), or the last failed read is older than 60 seconds. Replies are limited to `MCP_MAX_RESPONSE_BYTES` (default 262144). A failed refresh keeps the old tools, and the bot keeps running.
- **Names and limit:** each tool appears as `mcp_<name>`. At most 30 are used, read-only tools first.
- **Risk:** a tool counts as read-only only when the server marks it `readOnlyHint: true` and its name does not contain `delete`, `remove`, `overwrite`, `move`, `rename`, `write`, `create` or `update`. Everything else, including tools with no hint, is destructive and asks **Batal** / **Ya, lanjut**. Only text results are used, other content is replaced by `[konten non-teks dilewati]`.
- **Probe before deploying.** `scripts/mcp_probe.py` connects like the bot does and prints what the server offers. Run it from a checkout of this repo (the Docker image does not include `scripts/`), from the repo root, in an environment with `pip install -r requirements.txt`:

```bash
MCP_SERVER_URL=http://<host>:8000/mcp MCP_AUTH_TOKEN=<token-if-any> python -m scripts.mcp_probe
```

  `python scripts/mcp_probe.py` works too when the repo root is on `PYTHONPATH` (for example `PYTHONPATH=.`). Without it Python reports `No module named 'app'`. The URL must be reachable from where you run it, so inside the compose network `drive-mcp` only resolves from a container on that network. Output:

```text
Protocol version: 2025-06-18
Session id assigned: yes
  <tool name> read_only=true risk=read
  <tool name> read_only=unset risk=destructive
Tools: <count>
```

  It prints the negotiated protocol version, whether a session id was assigned (never the id), one line per tool with the server's read-only hint (`true`, `false` or `unset`) and the risk the bot computes (`read` or `destructive`), and the tool count. The URL and token are never printed. Exit code 0 is ok, 1 is a connection or auth failure (`Gagal terhubung: <error type>`), 2 is a missing or invalid `MCP_SERVER_URL`.

## Database change

On every start the bot creates two tables in `bot.db` if they are missing: `agent_turn` (chat context) and `agent_pending` (confirmations). The routine kind `agent` needs a wider `CHECK` constraint on the `routine` table. On the first start with this version, the bot rebuilds that table once, in one transaction, and first writes a backup next to the database (`/state/bot.db.pre-agent.bak`, `bot.db.pre-lms.bak` too when the `lms` kind is also missing). Later starts do nothing. If the rebuild fails, the bot logs 
outine kind migration failed and raises a migration error.

## Known limits of the agent

- The MCP protocol era of your gerbang-drive is not verified. Run `scripts/mcp_probe.py` against the real server and read the printed protocol version and tool hints first.
- MCP tools are discovered at runtime, so what the agent can do with files depends on the tools the server offers and on how it marks them. With no read-only hints, every file tool asks for confirmation.
- The final answer is not streamed token by token. Only status lines show while it works.
- The NIM free tier has rate limits (40 requests per minute, shared with Hindsight). The bot limits itself to `AGENT_RPM_LIMIT` and falls back to Gemini and Groq, which have their own limits.
- A model can call the wrong tool or answer wrongly. Check an answer before you act on it, and remember `memory_retain` and `note_save` write without a confirmation.

## File actions (Phase 5)

The agent acts on the Drive in three separate ways:

- **Drive listing, search, read and write** come from the Gerbang Drive MCP server (`gerbang-drive` repo) as `mcp_*` tools. The bot discovers them at runtime, so new write tools there need no change here. Tools the server marks `destructiveHint: false` and that do not overwrite run without asking (create a new file, append). Anything else, or a call with `overwrite`/`replace`/`force`/`recursive`, shows a Batal / Ya, lanjut confirmation first. Destructive tools never run from a routine.
- **`drive_upload(title, filename?, folder?)`** saves the latest Telegram photo or file to Drive through gerbang-drive `/upload` (the bot mount stays read-only). Names are clean kebab-case without timestamps, from your explicit file name, a tidy original name, or a title the agent writes from what it saw or read (first PDF pages, text, docx). It never overwrites (`on_conflict=rename`) and reports the final path. The file is streamed from Telegram, nothing is written to `/tmp`.
- **`drive_send(path)`** sends an existing Drive file to Telegram. It reads the Drive through a read-only mount (`DRIVE_ROOT_DIR=/data/drive`, compose mounts `${DRIVE_HOST_PATH}:/data/drive:ro`). It streams the file, refuses `..`, symlinks, `.env`, `*.db`, `state/` and `.git/`, and files above `DRIVE_SEND_MAX_MB` (45).
- **`lms_materi_baru` / `lms_materi_ambil`** list new LMS materials and download one on request, to `courses/_materi/<matkul>/` and/or Telegram. Several matches produce a numbered list and nothing is downloaded until you pick a number. Saving to the Drive needs the writable `_materi` mount (uncomment it in `docker-compose.yml` after host prep). Limits: `LMS_ONDEMAND_MAX_MB` (45) and `AGENT_ROUTINE_MAX_DOWNLOADS` per routine run (3). Files are never overwritten.
- **`lms_tugas_detail`** answers "buka soal tugasnya" or "apa soal UAS Entrepreneur?" by reading one assignment live (no local cache). Flow: `query` (keywords) or `choice` (number from an earlier numbered list) selects the assignment from the local LMS data; the bot then calls `mod_assign_get_assignments` (description `intro`, `introattachments`, and `activity` when Moodle returns them) and `mod_assign_get_submission_status` (submission and grading status). A failed status call only drops the status line. Attachments: PDF, DOCX and TXT are read locally, scanned PDFs and images go through the Media Perception Worker (see above). Caps: `LMS_TUGAS_DETAIL_MAX_ATTACH` (3 per call, `lampiran` picks one by number or part of its name), `LMS_TUGAS_DETAIL_TEXT_MAX_CHARS` (6000 characters of instruction and attachment text), `LMS_TUGAS_DETAIL_MAX_MB` (8 MB per attachment held in memory, effective cap is the smaller of this and `LMS_ONDEMAND_MAX_MB`; lower than the 45 MB download cap because the container has only 150 MiB). With `simpan_ke_drive=true` (only when you ask for the original file) the attachment is saved to `courses/_materi/<matkul>/soal/` and a preview button appears, like `lms_materi_ambil`. The upload goes through the Drive uploader (`DRIVE_MCP_BASE_URL`/`TOKEN`), so it does not need the `_materi` mount. The original file is saved even when the bot cannot read it (for example PPTX or XLSX) as long as it is within the size cap and an allowed type; every attachment that is not saved gets a reason in the result. A save that fails is reported as failed and does not count as done for the claim guard. An empty page, a missing attachment or an LMS error is reported as such, never filled in with invented questions. Privacy: the instruction text and the extracted attachment text are sent to the LLM provider (and image attachments to the media provider) as data, the token only travels in the POST body of the LMS call and is never logged. **Unverified:** real Example University LMS responses (which of `intro`, `introattachments`, `activity` it returns), downloading `pluginfile.php` attachments with the token in the POST body, real Telegram rendering and real model behavior. Check the response shape with `python -m scripts.lms_probe --assign <id>` (prints keys and types only). Spec: `.kiro/specs/lms-tugas-detail/`.

## LMS schedule, submit and announcements (Phase 6)

- **Schedule from the LMS.** Each sync reads `jadwal_kelas` (a JSON list of sessions with day, hours and room) and the lecturer contacts from `core_course_get_courses_by_field`. `/jadwal`, `lms_jadwal`, `jadwal.md` and `snapshot.json` then show time, room and lecturer without `LMS_SCHEDULE_FILE`. If the file is also set, its entries replace the LMS entry for the same course, day and start time. A course without `jadwal_kelas` is simply skipped.
- **Submit an assignment.** Send a file with a caption such as "Kumpulin file ini ke tugas UAS Pemrograman Web", name a Drive file, or give a text answer. The agent first runs `lms_tugas_cek` (open or locked, cutoff, file type and size, current status, no change made), then shows a card with course, task, deadline, source and action, with the buttons Batal / Ya, kirim ke LMS. Only after Ya does it upload the file to the LMS draft area, save the submission (and press the final submit when the assignment needs it), then read the status back and report what the LMS recorded. A card works once, expires after 15 minutes, and submitting is refused in routines. The LMS error text is shown when it refuses. Files from Telegram are limited to 20 MB (Bot API). **Several files.** "Kumpulkan kedua tugas ini ke uas entre" resolves the assignment by fuzzy name match (abbreviations and typos; asks once only when several assignments tie) and takes the files from, in order: the ones you name, the attachment of this message, the files remembered in this chat (the saved Drive copy is preferred), then the Drive folder `courses/<matkul>` (one file is used, several trigger one question). The card lists every file. On confirmation each file is uploaded to the same Moodle draft area, then one `mod_assign_save_submission` is sent; success needs every file name to be read back from the LMS. If the assignment accepts fewer files than you have (Moodle `maxfilesubmissions`), the bot explains the limit and offers to submit one of them or to zip them, and never swaps a file silently. Type and size limits are checked per file. Nothing is sent to the LMS before the card is confirmed. **Assignments with file and online text both enabled.** Moodle runs the save of every enabled plugin, and the online text plugin fails with "Error writing to database" when `onlinetext_editor` is missing. When `onlinetext` is enabled the bot therefore also sends `onlinetext_editor` (existing text and format carried back unchanged, empty otherwise, with a fresh draft itemid from `core_files_get_unused_draft_itemid`); file-only assignments keep the old payload. If the existing text embeds images or files the bot refuses instead of risking their loss. A failed submit names the step (`langkah=unggah_draft`, `simpan_pengumpulan`, `kirim_final` or `verifikasi_status`) in the reply and in the session action trace. **Unverified:** real Example University Moodle behavior. Check the assignment flags with `python -m scripts.lms_probe --assign <id>` and test with one file on a draft-state assignment. Spec: `.kiro/specs/lms-submit-onlinetext/`.
- **Announcements, quizzes, grades.** `lms_pengumuman`, `lms_quiz` and `lms_nilai` read the LMS live. The quiz list shows open and close times only, not your attempt status.

## Claims without a tool (guard auto-retry)

When the model answers "sudah dihapus/disimpan/dikirim/dikumpulkan" but no matching tool succeeded in that turn (a pending confirmation card counts as backed), the draft is not sent. The agent adds an internal correction message and calls the model once more with the same tools, at most once per turn and only if enough time and steps remain. If the retry calls the tool, the normal result or confirmation card follows. If it still claims, the reply becomes a short honest message ("Aku belum benar-benar menghapus apa pun. Coba ulangi ..."). That turn stores only the user message in the chat context, never the false claim, and stored assistant rows containing the old "Catatan: aku tidak melihat hasil sukses..." note are ignored when history is loaded. Normal turns cost no extra model call.

## Agent harness and evals (Phase 7)

- **Tool selection.** The bot offers the model only the tools of the domain it detects (LMS, memory, Drive, notes, routines). A request that is unclear, spans more than two domains or has an image gets every tool, and if the model asks for a tool it was not offered, all tools are opened from the next step. `AGENT_TOOL_FILTER=false` turns this off.
- **Context.** The system prompt ends with a short block: memory banks, whether the LMS and Drive are active, and the attached document if any.
- **Errors that help.** Unknown tool names, bad arguments, timeouts and not-found results come with the closest names, the expected parameters or the known banks.
- **Loops and false claims.** An identical repeated tool call is not run again. If an answer says something was saved, sent, deleted or submitted but no tool succeeded, a note is added to the answer.
- **Evals.** `python -m app.agent.evals` runs 35 scenarios offline with a scripted model (also part of `pytest`). `--compare` shows the new harness against the legacy one. `python -m app.agent.evals --live [--compare]` uses your real provider from the environment or `.env`; tools are stubs, so nothing is sent or changed. Design and sources: `.kiro/specs/agent-harness/design.md`.
