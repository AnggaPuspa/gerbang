# Tasks: vision, upload and naming

- [x] 1. Add the `pypdf` dependency
- [x] 2. Contextual note names: `app/naming.py`, `capture/notes.py`, `capture/writer.py` (no-clobber `os.link`), `capture/service.py`, update tests that asserted the old name
- [x] 3. Upload: `app/uploads/` (client, Telegram stream, snippets, recent attachments, intent), `app/agent/tools_upload.py`, handlers, routing for `DOCUMENT_FILE`, config and secret redaction
- [x] 4. Tests for naming, upload client, tool, snippets, handlers, config and routing
- [x] 5. README, `.env.example`, `docker-compose.yml` comment, this spec
- [ ] 6. Manual: real NIM and Gemini vision calls on photos
- [ ] 7. Manual: real Telegram files (photo, PDF, docx, 20 MB limit)
- [ ] 8. Manual: real upload to gerbang-drive with `DRIVE_WRITE_ENABLED=true` (needs gerbang-drive PR #4 deployed)
- [ ] 9. Manual: measure RAM with `docker stats` while reading and uploading a large PDF (target below 150 MiB)
