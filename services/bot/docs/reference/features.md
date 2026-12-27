# Features

What the bot can do. Details of each feature are in [explanation](../README.md#explanation).

- Quick Capture: text, link, forward, voice note or photo saved as a note in `notes/YYYY/<slug>.md` (clean name from the content, no timestamp; see [Note and upload names](../explanation/note-and-upload-names.md))
- `/catat <isi>` forces a note, even during a conversation
- `/last`, `/undo`, Hapus button
- `/ask`, `/refresher`, `/quiz`, `/jawab` via OpenRouter (multi-key rotation, model fallback)
- Follow-up chat: after `/ask`, type the next question directly (or reply to an answer), `/selesai` to end
- Routines: `/routine` creates, lists, pauses, runs and deletes scheduled reminders, memory digests, the study refresher and the morning brief
- Course picker: `/matkul` chooses which `courses/` course feeds `/quiz` and `/refresher`
- LMS (Moodle, read-only): `/jadwal`, `/tugas`, `/materi`, `/lms`, staged deadline reminders, a daily `lms` routine digest, LMS context in `/ask`, and sync docs for Hindsight and the MCP server
- Interactive Telegram UI: `/start`, `/menu` and `/help` open a home card with buttons, and hubs for LMS, study, routines and status edit the same message in place
- `/status`, `/model`
- Pipeline monitor and optional morning brief (no LLM)
- Attachments (agent on): photos and documents are read (vision, PDF/docx/txt snippets) and can be uploaded to Drive with a clean name, for example a photo with caption `up ke drive`
- Personal agent (optional): free text and photos go to an AI agent with tools for memory, LMS, notes, routines and Drive files (via gerbang-drive), with fallback NVIDIA NIM -> Gemini -> Groq. With no provider key the bot behaves as before
