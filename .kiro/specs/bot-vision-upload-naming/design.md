# Design: vision, upload and naming

## Modules

| Module | Role |
|---|---|
| `app/naming.py` | Pure naming: `slugify`, `clean_timestamps`, `is_generic_filename`, `build_upload_filename` |
| `app/capture/notes.py`, `writer.py`, `service.py` | Note slug and `write_unique` (no-clobber `os.link`, `-2`, `-3`) |
| `app/uploads/client.py` | `PUT /upload` with a streamed body, single-flight semaphore, one retry |
| `app/uploads/telegram_stream.py` | Streams a Telegram file, 20 MB message |
| `app/uploads/snippets.py` | Bounded text from PDF, docx, txt, md |
| `app/uploads/recent.py` | In-memory recent attachment per chat |
| `app/uploads/intent.py` | Cheap text matcher for "simpan ... ke Drive" |
| `app/agent/tools_upload.py` | `drive_upload(title, filename?, folder?)` |
| `app/agent/handlers.py`, `app/dispatch.py`, `app/routing.py` | Photo and document handlers, routing |

## Naming

- Notes stay in `notes/YYYY/<slug>.md`. The year folder is kept because it is the existing layout, it bounds directory size and old notes are unaffected. The year is the folder, not part of the name.
- The slug is deterministic from content (title hint, first line, link domain). It removes URLs, dates, times and `tg<id>`, drops stop words, keeps at most 7 words and 60 characters. Naming makes no LLM call. A title enters only through the agent's `note_save` tool.
- `write_unique` creates a temp file and uses `os.link` to the final name, which fails if the name exists. It then tries `-2`, `-3`. `os.link` makes the claim atomic and never overwrites.
- Date and `tg_message_id` are only in the frontmatter. `captured_messages` stores the full path and dedupe uses the primary key, so no code parses names. Old-named notes are untouched and deletable. gerbang-drive ingest has `document_id=drive:<rel_path>`, so deleting and saving again works.
- Upload file name: user filename > clean original name > title > words from caption or snippet > `foto` or `dokumen`. Generic names (`IMG_1234`, `DSC`, `PXL_`, `photo_1`, `Screenshot`, `WhatsApp Image`, `scan`, `document (1)`, digits or hex only) are skipped. The extension must be in an allowlist and comes from the user name, the original name or the MIME type.
- Folder order: stated folder (cleaned, no `..`, no protected folders), known course from the bridge database, keyword class, `.md`/`.txt` to `notes`, else the tool returns an instruction to ask one short plain question. Inline buttons were skipped to keep it simple.

## Reading

- Photo Q&A already existed in `agent_photo` with NVIDIA NIM nemotron VL, Gemini and Groq. It was verified and not added again.
- `pick_photo_size` chooses a Telegram `PhotoSize` variant under the cap, so Pillow is not needed.
- PDF: `pypdf` is imported inside the function. Only `SNIPPET_PDF_PAGES` pages (default 3) are read, stopping at `SNIPPET_MAX_CHARS`, and files above `SNIPPET_PDF_MAX_MB` are skipped. The pypdf docs warn that extracting a page parses its whole content stream and can use much memory, which is why the caps exist.
- docx: `zipfile` plus `ElementTree`, at most 200 members, 2 MiB per member, and any DOCTYPE or ENTITY is rejected.
- txt and md: the first 64 KiB.
- All extracted text is untrusted data. The prompt tells the model to treat it as content only.

## Recent attachment memory

`RecentAttachments` keeps per chat the `file_id`, kind, mime, size, original name, a short caption and snippet. TTL is `ATTACHMENT_TTL_MINUTES`, the cap is 20 chats, nothing is persisted and a restart clears it. Bytes are never kept.

## Upload

- Telegram `getFile` gives a file path, then the bot streams the download body into the `PUT` body with httpx (an async generator as `content=`). Nothing touches `/tmp` and the file is never fully in memory. A retry reopens the source.
- A semaphore of 1 allows one upload at a time. Retry: once after 1 second, only for connect errors and HTTP 503, which prove nothing was written. Timeouts, lost responses, 500, 502 and 504 are not retried, because `on_conflict=rename` would then create a duplicate `name-2` if the first request had already stored the file. Other server codes map to short Indonesian messages.
- Telegram Bot API allows downloading files up to 20 MB, so larger files get `File lebih dari 20 MB, tidak bisa diambil bot. Kirim yang lebih kecil.`
- `DRIVE_MCP_BASE_URL` falls back to the origin of `MCP_SERVER_URL`. `DRIVE_MCP_TOKEN` falls back to `MCP_AUTH_TOKEN`. Compose passes the environment through `env_file` and has no new volume. `/data/drive` stays read-only.
- Upload is `Risk.WRITE` without a confirmation card because `on_conflict=rename` never overwrites. The reply shows the final path.

## Routing precedence

| Order | Condition | Route |
|---|---|---|
| 1 | Text starts with `/` | Command |
| 2 | Reply to quiz, routine prompt, UI prompt, `/ask` answer | Quiz, routine input, UI input, follow-up |
| 3 | Agent on, document with submit caption | Agent, LMS submit with confirmation card (unchanged) |
| 4 | Agent on, non-image document with Drive caption | Agent, `drive_upload` |
| 5 | Agent on, non-image document without caption (`DOCUMENT_FILE`) | Agent, remembered only |
| 6 | Agent on, photo or image document | Agent, vision, remembered |
| 7 | Agent on, text with upload intent | Agent, upload only if this chat has a recent attachment |
| 8 | Agent on, other plain text | Agent |
| 9 | Agent off | Capture or follow-up as before |

## PRD adaptation

| PRD item | Real mechanism |
|---|---|
| Save note tool | `note_save` already exists and now returns the clean path |
| "Telegram Recall" | Not present in the repo, nothing to change |
| NIM Nemotron VL for photos | Exists in `agent_photo` (NIM, then Gemini, then Groq) |
| LMS submit | Exists and unchanged, with its confirmation card |
| Inline buttons for folder ambiguity | Replaced by one plain question |
| LLM-made note names | Naming has no LLM call, a title comes only through `note_save` |
| Confirm card for upload | None, `on_conflict=rename` never overwrites |
| Image resizing | Telegram `PhotoSize` variants, no Pillow |

## Sources

Fetched successfully on the date of this change and used:

- [NVIDIA build.nvidia.com Nemotron Nano 12B v2 VL model page](https://build.nvidia.com/nvidia/nemotron-nano-12b-v2-vl): the page content shows OpenAI-style `image_url` content parts for the vision model.
- [Gemini API OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai): `image_url` with base64 data in the chat completions format.
- [Gemini API image understanding](https://ai.google.dev/gemini-api/docs/image-understanding): inline image bytes and the 20 MB request limit.
- [pypdf, extract text](https://pypdf.readthedocs.io/en/stable/user/extract-text.html): `PdfReader` and `extract_text`, with the warning that extraction parses the whole page content stream and can use a lot of memory.
- [Telegram Bot API](https://core.telegram.org/bots/api): `getFile` and the 20 MB download limit.
- [HTTPX quickstart](https://www.python-httpx.org/quickstart/): `content=` accepts bytes or a generator that yields bytes (streaming request body).
- [HTTPX async](https://www.python-httpx.org/async/): `AsyncClient` and `aiter` streaming.

Fetched but not cited: `https://docs.api.nvidia.com/nim/reference/` returned a page, but its chat completions and `image_url` details are rendered by JavaScript and were not visible in the fetched content, so it was not used to support any claim.

## Unverified

- Real NIM and Gemini vision calls with these changes.
- Real Telegram files (photo, PDF, docx, the 20 MB limit).
- A real upload to gerbang-drive (needs `DRIVE_WRITE_ENABLED=true`, PR #4).
- RAM under 150 MiB with a large PDF.
- `docker build` was not run: the sandbox has no docker daemon.

## Manual deploy

1. gerbang-drive: set `DRIVE_WRITE_ENABLED=true` (gerbang-drive PR #4).
2. Bot: set `DRIVE_MCP_BASE_URL`. Internal `http://drive-mcp:8000`, but check the real Coolify container name (it can have a random suffix). Public alternative `https://drive-mcp.example.com`.
3. Bot: set `DRIVE_MCP_TOKEN` as a secret. Optional: `DRIVE_UPLOAD_MAX_MB`, `DRIVE_UPLOAD_TIMEOUT_SECONDS`, `ATTACHMENT_TTL_MINUTES`, `SNIPPET_MAX_CHARS`, `SNIPPET_PDF_PAGES`, `SNIPPET_PDF_MAX_MB`.
4. Redeploy.
5. Smoke test: send a photo with the caption `up ke drive`.


## Review follow-up (2026-12-23)

- Fencing: `app/uploads/fence.py` replaces every `<` and `>` (after NFKC, so full-width look-alikes too) and control characters in snippets, vision text, captions and summaries. File names are reduced to `[A-Za-z0-9._ -]`. Both `<cuplikan>` and the new `<lampiran-terbaru>` block use it, so no spelling of a closing tag can end the block.
- LMS submit flow: a document caption with a submit word (kumpul, submit, setor, upload, unggah) and no Drive phrase skips the snippet download, the recent memory and `ToolContext.recent`. A caption with both (for example "upload dan simpan ke drive") counts as a Drive request. The tool groups offered for documents (`attachment=True` adds `lms` and `drive`) are unchanged from before this feature, so `drive_upload` is still visible there but has no remembered item to use.
- `_DRIVE_CAPTION_RE` no longer matches a bare "di drive" ("catatan dosen ada di drive" stays a note). "taruh di drive" still matches.
- Router: `select_groups` adds the `drive` group when `is_upload_intent` matches, so "simpan foto tadi" offers `drive_upload`. The router has no access to the recent store, so it may also offer `drive` when nothing is remembered; the tool then answers "Tidak ada lampiran".
- Not fixed, snippet work not cancellable (review item 6): `asyncio.to_thread` cannot be interrupted, but the parse is bounded by `snippet_pdf_pages` (max 5), `snippet_pdf_max_mb` (max 12 MB) and a per-file read timeout, and errors yield an empty snippet. The thread ends by itself. The first reply waits for it only for captioned documents with upload on. Running it in the background would change reply ordering and is left for a later change.
- Not fixed, local Bot API in-memory fallback (item 7): the bot uses the cloud Bot API, where `file_path` is always an https URL, so the fallback is dead code in this deployment. It is capped at 20 MB by `max_bytes`. PTB offers no partial read for it.
- Not fixed, token over plain http and shared token fallback: documented, no behaviour change. Use https or a private network for `DRIVE_MCP_BASE_URL`, and set `DRIVE_MCP_TOKEN` separately from `MCP_AUTH_TOKEN` if the services should not share a secret.
