# Commands

| Command | What it does |
|---|---|
| text, link or forward (agent off, no open conversation) | Saves it as a note in `notes/` |
| free text or photo (agent on) | Goes to the personal agent. Forwards, URL-only messages, voice notes and replies to other messages are still saved as notes (see Personal agent) |
| `/baru` | Clears the agent chat context (agent on). Not in the Telegram `/` menu |
| voice note, audio, photo | Transcribes or reads it and saves a note (see Daily capture) |
| `/catat <isi>` | Saves `<isi>` as a note, whether or not a conversation is open |
| `/start`, `/menu`, `/help` | Opens the interactive home card (see Interactive menu) |
| `/last` | Lists the 5 most recent captures |
| `/undo` | Deletes the most recent capture |
| `/ask <question>` | Answers from discovered Hindsight banks. No bank name needed. Optional override: `/ask @app-alpha <question>` or `/ask bank:app-alpha <question>` |
| plain text during a conversation, or a reply to an `/ask` answer | Continues the conversation (follow-up chat) |
| `/selesai` | Ends the current follow-up conversation |
| `/routine` | Lists your routines with buttons to pause, resume, run now, edit and delete |
| `/routine baru <teks>` | Drafts a routine from free text, shows a card with **Simpan**, **Ubah** and **Batal** |
| `/matkul` | Opens the course picker and sets the active course |
| `/refresher` | Sends 3 short concepts and 1 quiz question from the active course (or all of `courses`) |
| `/quiz` | Sends 1 quiz question from the active course (or all of `courses`) |
| `/jawab <answer>` | Grades your answer to the active quiz (replying to the quiz message also works) |
| `/jadwal [hari ini\|besok\|minggu\|<hari>]` | Class schedule from LMS (`minggu` = whole week, `hari minggu` = Sunday) |
| `/tugas` | Pending LMS assignments with deadline (WITA) and time left |
| `/materi [kata kunci]` | Lists recent course materials, or searches them (all words must match, accents and case ignored) |
| `/lms` | LMS sync status. `/lms sync` runs a sync now, `/lms jeda [jam]` snoozes notices (default 8 h), `/lms lanjut` resumes |
| `/status` | Shows capture counts, service health, ingest state and OpenRouter keys |
| `/model` | Shows the model chain and key health (no keys printed) |
