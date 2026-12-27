# Requirements: vision, upload and naming

## Introduction

The agent of `gerbang-bot` reads photos and documents, uploads attachments to the Drive through gerbang-drive `/upload`, and names notes and uploaded files from their content without timestamps.

## Requirements

1. **Note names.** A note is `notes/YYYY/<slug>.md`. The slug is deterministic, kebab-case ASCII, at most 7 words and 60 characters, with no date, time or `tg<id>`. The year stays as the folder. Date and `tg_message_id` are only in the frontmatter.
2. **No overwrite.** A name clash gets `-2`, `-3`, ... through a no-clobber `os.link`. An existing note is never replaced.
3. **Old notes.** Notes with the old `YYYY-MM-DD-HHMM-tg<id>.md` name are not touched. `/last`, `/undo` and delete use the stored path, so they still work. gerbang-drive ingest uses `document_id=drive:<rel_path>`, so delete and save again works.
4. **Reading photos.** Photo Q&A uses the existing `agent_photo` (NIM nemotron VL, Gemini, Groq). It picks a `PhotoSize` variant under the size cap. No Pillow.
5. **Reading documents.** PDF through `pypdf` (lazy import, page and byte caps), `.docx` through `zipfile` and `ElementTree` with bounds and no DTD or entities, `.txt` and `.md` from the first 64 KiB. Extracted text is untrusted data.
6. **Recent attachment.** The latest photo or file per chat is kept in memory with `file_id` and metadata only, for `ATTACHMENT_TTL_MINUTES`, with a cap on chats. It is lost at restart.
7. **Upload.** `drive_upload` streams Telegram to `PUT {DRIVE_MCP_BASE_URL}/upload` with `on_conflict=rename`, with no `/tmp` file and no full file in memory. One upload at a time. A 500, 502, 503, 504, network error or timeout is retried once. Files above 20 MB get a clear message.
8. **Upload names and folders.** File name order: user file name, clean original name, title, caption or snippet words, `foto` or `dokumen`. Generic camera and messenger names are not used. Folder order: stated folder, known course, keyword class, then one plain question.
9. **Routing.** Documents reach the agent (`DOCUMENT_SUBMIT`, `DOCUMENT_FILE`). Upload intent in text applies only with an attachment or a recent attachment. LMS submit is unchanged and keeps its confirmation card.
10. **Config and secrets.** New variables use the `_get*` helpers and `ConfigError` naming only the variable. `DRIVE_MCP_TOKEN` is redacted from logs. Text, captions, file ids, URLs and paths are not logged.
11. **Deployment.** `docker-compose.yml` passes environment only. No new volume. The bot stays under 150 MiB.
12. **Docs and tests.** README, `.env.example` and this spec are updated, with sources and unverified items listed. The full test suite passes.
