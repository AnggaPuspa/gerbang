# Interactive menu

`/start`, `/menu` and `/help` all send the same home card. Its buttons open screens that edit the same message in place, each with a back button.

The Telegram command menu (the `/` list) registers 6 commands: `menu`, `ask`, `catat`, `tugas`, `routine`, `help`. Every other command (`/last`, `/undo`, `/selesai`, `/jadwal`, `/materi`, `/lms`, `/matkul`, `/refresher`, `/quiz`, `/jawab`, `/status`, `/model`) is still registered and works when typed. The home card's **Semua Perintah** button lists them all. An unknown command gets a short hint to open `/menu`.

Screens:

- **LMS hub**: buttons for Tugas, Jadwal (Hari ini, Besok, Minggu), Materi (with search), Sync Sekarang and Jeda Notif (3, 8 or 24 hours, then Lanjutkan to resume). It shows the last sync, counts and notification state.
- **Study hub**: Refresher, Kuis and Pilih Matkul, with the active course shown. After a quiz you can reveal the answer or ask for another question.
- **Status & Model**: pipeline status, model chain and key health, a Refresh button and the **Mode Senyap** toggle.
- **Routines**: the same list as `/routine`. Each routine is labeled 🟢 (active) or ⏸ (paused), and **➕ Baru** starts a new routine (reply to the prompt with the schedule and text).

Capture confirmation. A saved note gets a short confirmation with buttons: **Undo** (only for the newest capture), **5 Terakhir**, **Hapus** and a copy-path button. **Hapus** asks first (**Batal** or **Ya, hapus**). Voice, link and photo confirmations add a collapsed preview quote. The original message gets the ✍ reaction when the note is saved.

`/ask` answers. The answer is followed by a collapsed, expandable quote that lists the source banks. Buttons: **Lanjut** (reply to ask the next question), **Ganti Bank** (pick one bank or all banks), **Simpan jadi Catatan**, **Selesai**, and a copy button with a short summary.

LMS notices. Deadline reminder messages carry **Lihat Tugas** (opens the task list) and **Jeda 3 Jam** (snoozes notices for 3 hours).

Mode Senyap (Quiet_Mode). Toggle it in Status & Model. While it is on, a saved note gets only the ✍ reaction: no reply and no buttons. Slow captures (voice, photo, link) show the 👀 reaction instead of a progress message. A failed capture is still answered. The setting is stored in the bot database and survives restarts. It is separate from `LMS_QUIET_START` / `LMS_QUIET_END`, which defer LMS notices.

Streaming. While `/ask` works, the bot shows a live draft (Bot API `sendMessageDraft`): first a "thinking" placeholder, then status lines, then the answer as it is generated. The final message replaces the draft. Drafts are used only in the private chat of `TELEGRAM_ALLOWED_USER_ID`. Set `ASK_STREAMING_ENABLED=false` to turn them off. If drafts fail, the bot logs the error type once and sends the normal reply.

Buttons use colors (blue, green, red) for the main, positive and destructive actions. Colored buttons need `python-telegram-bot>=22.7,<23` and a Telegram client released after 2026-02-09. Older clients show plain buttons.

Known limits:

- Streaming has no stop button. That needs Bot API 10.3 support in the library. The installed `python-telegram-bot` 22.8 supports Bot API 10.0.
- Reactions are limited to Telegram's allowed emoji list for bots. The bot uses ✍. 📝 is not allowed.
