# Tasks: multi-attachment routing

- [x] 1. Attachment list per chat, `ATTACHMENT_MAX_ITEMS`, numbered rows in the agent context, `drive_upload` `files` selection and batch save (`tests/test_multi_attachment.py`)
- [x] 2. Folder routing from evidence (`app/uploads/folder_choice.py`, `tests/test_folder_choice.py`)
- [x] 3. Fuzzy assignment match and multi-file plans, card and submit (`app/lms/task_match.py`, `app/lms/submit.py`, `app/agent/tools_lms_submit.py`, `tests/test_multi_submit.py`)
- [x] 4. Eval scenarios (nine), router rule for submit of saved files, guard fix for routed and batch saves, privacy and acceptance tests (`tests/test_multi_acceptance.py`), README, `.env.example`, this spec
- [ ] 5. Manual, on the VPS (see below)

## Manual verification

1. Send two PDFs without caption, then "yang ppt nya juga masukin" with a PPT: the bot lists all three and does not ask "PPT-nya mana?".
2. Send three files, then "simpan semua ke Drive": three replies lines with final paths.
3. Send a report whose cover names a course while a folder of another course exists: it lands in the cover course folder.
4. Send a file with no course clue: general folder or one question.
5. After a save, check there is no "Mau saya kirim file-nya ke sini?".
6. "Kumpulkan kedua tugas ini ke uas entre": the card lists both files; tap Batal first (nothing reaches the LMS), then repeat and confirm on a test assignment. Check in the LMS that both files are in the submission.
7. Try an assignment that accepts one file: the bot explains the limit and offers a choice.
8. Tap "Obrolan Baru", then ask "kumpulkan tadi": the list is empty and the bot asks for the file.
9. Check the bot log: no file names, paths or message text from the new lines.
