# Release checklists

Manual checks to run after deploying. They need real services, a phone, and the VPS, so they cannot be automated.

## Manual checklist for follow-up chat and course quiz

Run this after deploying the follow-up chat and `/matkul` features. The bot uses the same container, and the new features add no Python dependency.

1. **Follow-up chat.** Send `/ask <question>`. Reply to the answer with a related question and check that the bot answers. Reply to the new answer once more and check that it still answers.
2. **Idle expiry.** Wait longer than `FOLLOWUP_IDLE_MINUTES` (default 15 minutes). Check that the conversation ends. Then send plain text and check that it is saved as a note.
3. **Course folder.** In FileBrowser, create a folder under `courses/` (for example `courses/datamining/`) and upload one file. Wait for gerbang-drive to register the file, then send `/matkul`. The new folder should appear as a button without a redeploy.
4. **Memory limit.** On the VPS run `docker stats --no-stream <container>` while the bot is idle and again after steps 1 to 3. Memory usage must stay below the 150 MiB limit.

## Manual checklist for daily capture and routines

These checks need real services and cannot be automated. Run them after deploying.

1. **Voice note.** Send one real Telegram voice note and confirm a `kind: voice` note appears in `notes/` with a sensible transcript. If every model in `CAPTURE_AUDIO_MODELS` rejects the Telegram OGG/Opus file, change the model list (the design describes a Gemini adapter as the fallback).
2. **Screenshot and JavaScript-only link.** With `CAPTURE_VISION_MODELS` set, send a screenshot and check that the note holds its text. Then send a link to a page that renders only with JavaScript and check that a note with the URL is still saved and the bot does not fail.
3. **Routine across a restart.** Create a routine for two minutes ahead with `/routine baru ingatkan aku ...`, tap **Simpan**, restart the container before it fires, and confirm that it fires exactly once.
4. **Memory under load.** On the VPS run `docker stats --no-stream <container>` while two 5-minute voice notes are captured at the same time. Memory must stay below the 150 MiB limit.
5. **15 minutes idle.** Send `/ask <question>`, leave the conversation idle for 15 minutes, and confirm that one short line appears and the buttons disappear. Then send plain text and check that it is saved as a note.

## Manual checklist for LMS

1. Host prep: create and `chown 1000:1000` the `_lms` folder (and `_materi` if downloads are on).
2. Set `LMS_WS_TOKEN` in Coolify (use `scripts/lms_probe.py` first to check what your LMS returns). Deploy.
3. Send `/lms` and check the sync status, then `/jadwal`, `/tugas` and `/materi`.
4. Check that `courses/_lms/` has `jadwal.md`, `matkul-aktif.md`, `tugas-status.md` and `snapshot.json`. Run `/lms sync` again and confirm the files are not rewritten (same inode and content).
5. After gerbang-drive ingests the `_lms` files, ask `/ask tugas apa yang deadline-nya terdekat`.
6. Confirm `/matkul` does not list `_lms` or `_materi`.
7. Reminders: create a test assignment with a deadline inside the next stage window and confirm exactly one message, none during quiet hours.
8. Check `docker stats --no-stream <container>` stays below 150 MiB.
9. Rotate the token if it was ever pasted into chat or a log.

## Manual checklist for the personal agent

These checks need the real providers, the real gerbang-drive and a phone. Run them after deploying with at least one provider key.

1. **MCP probe.** From a checkout, run `MCP_SERVER_URL=... MCP_AUTH_TOKEN=... python -m scripts.mcp_probe` against the real server. Read the printed protocol version, whether a session id was assigned, and the read-only hint and risk of each tool. Fix `MCP_SERVER_URL` or the server if it exits with 1 or 2.
2. **Plain question.** Send a plain question such as `siapa aku?`. Check for a normal answer with status lines and the buttons **Simpan ke Memori** and **Obrolan Baru**.
3. **Combined request.** Send one request that needs several sources, for example: cek deadline tugas LMS, cari file materinya di Drive, lalu simpan ringkasannya ke Second Brain. Check that it uses LMS, a file tool and `note_save`, and that the note appears in `/last`.
4. **Screenshot.** Send a screenshot. Check that the agent reads it and the answer has **Simpan ke Second Brain**.
5. **Create the three routines by chat.** Send the three examples from Agent routines (`Tiap pagi jam 07.30 WITA ...`, `Tiap Minggu jam 20.00 WITA ...`, `Ingetin aku besok jam 09.00 WITA kirim laporan.`). Open `/menu` -> ⏰ Rutinitas and check names, schedules and kinds.
6. **Run now.** Run one routine from the list or by chat and check that the result arrives.
7. **Quiet routine.** Make sure the LMS has no assignment due within 3 days. Check that the 07.30 routine sends nothing on its own run, and that a manual run says `Tidak ada yang perlu dilaporkan.`
8. **Restart.** Restart the container. Check that the routines are still listed, and that a routine that came due during the restart fires once.
9. **Fallback.** Set a wrong `NVIDIA_API_KEY` (with a Gemini or Groq key and model set), restart, and send a question. Check that the answer arrives from Gemini or Groq. Restore the key afterwards.
10. **Delete confirmation.** Ask the agent to delete a routine. Check that it shows **Batal** and **Ya, lanjut** and deletes only after **Ya, lanjut**.
11. **Memory.** On the VPS run `docker stats --no-stream <container>` while idle and after the steps above. Memory must stay below the 150 MiB limit.

## Manual checklist for vision, naming and upload

1. On gerbang-drive set `DRIVE_WRITE_ENABLED=true`.
2. In the bot's Coolify environment set `DRIVE_MCP_BASE_URL`. Internal: `http://drive-mcp:8000`, but check the real container name in Coolify (it can have a random suffix, see Host preparation step 4). Public alternative: `https://drive-mcp.example.com`. Set `DRIVE_MCP_TOKEN` as a secret. Optionally set `DRIVE_UPLOAD_*`, `ATTACHMENT_TTL_MINUTES`, `SNIPPET_*`.
3. Redeploy both services.
4. Smoke test: send a photo with the caption `up ke drive`. Check the reply path, the clean name, and the file in the Drive.
5. Send a PDF without a caption, then `simpan ke drive`. Check the name and folder, and that a second save gets `-2`.
6. Send a photo and ask what is in it. Check the vision answer.
7. Save a note and check `/last` shows `notes/YYYY/<slug>.md`; delete it and save it again.
8. Check `docker stats --no-stream <container>` stays below 150 MiB, also with a large PDF (not measured yet).

## Manual checklist for the UI overhaul

These checks need a real phone and the real bot. Run them after deploying.

1. **Command menu.** Open the `/` list in the chat and check that it shows 6 commands: menu, ask, catat, tugas, routine, help.
2. **Home grid.** Send `/menu` and check that the home card and its button grid render.
3. **Edit in place.** Tap a few buttons (LMS, Study, Status & Model, Back) and check that the same message changes instead of new messages appearing.
4. **Reaction.** Send a plain note and check that the ✍ reaction appears on it.
5. **Streaming.** Send `/ask <question>` and check that a draft preview shows while the bot works, then is replaced by the answer.
6. **Colored buttons.** Check that blue, green and red buttons render on a current client.
7. **Mode Senyap.** In Status & Model, turn Mode Senyap on, then send a note. Only the ✍ reaction should appear. Turn it off again.
