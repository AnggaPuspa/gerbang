# Requirements: multi-attachment routing

## Introduction

A chat can receive several files in a row (also as a Telegram album). The bot must keep them all, save them to the right Drive folder from evidence in the file, and submit several files to one LMS assignment after a single confirmation. Before this change only the latest attachment was remembered, folder choice trusted an existing folder name, and an assignment submission took one file.

## Requirements

1. **Attachment list.** Each chat keeps a numbered list of attachments (`file_id` and metadata, never bytes), capped by `ATTACHMENT_MAX_ITEMS` (default 10, 1-30), each item expiring after `ATTACHMENT_TTL_MINUTES`. The same file sent twice counts once. Album items are all kept. `/baru` and the "Obrolan Baru" button clear the list.
2. **Selection.** `drive_upload` takes an optional `files` list (number, name part, or `semua`). Without it the latest attachment is saved. Two PDFs without caption followed by "yang PPT-nya juga masukin" are both known and saved without asking which PPT.
3. **Batch save.** "Simpan semua ke Drive" saves every selected file, reports a path per file, reports failures per file, and asks at most one folder question for the files that have no clear folder.
4. **Folder from evidence.** Without a named folder the order is cover or first page, conversation topic, file name, then the general folder or one question. An existing folder name alone is never a reason. A report whose cover names Entrepreneur goes to the Entrepreneur folder (or the general assignment folder when unsure), not to a similarly named `datamining` folder. A folder named in the user message is always kept. A folder the model chose without the user naming it is replaced (or asked about) when the cover clearly names another course. Without LMS courses no course folder is chosen.
5. **No send-back offer.** After saving a file the user uploaded, the reply shows the final path and name and does not offer to send the file back. One relevant next step (for example submitting to the LMS) may be offered.
6. **Multi-file submit.** "Kumpulkan kedua tugas ini ke uas entre" prepares a submission to UAS Entrepreneur with both files, without asking which course, without asking for a re-upload or a path. The confirmation card lists all files.
7. **Fuzzy assignment match.** Abbreviations and typos ("entre", "entreprenour") resolve to one assignment. Candidates are asked about only when several tie.
8. **Assignment limits.** An assignment that accepts fewer files than supplied gets an explanation of the limit and a sensible offer (choose one, or zip). The bot never replaces a file silently. Type and size are checked per file, duplicate names are refused.
9. **Confirmation.** No submission reaches the LMS before the user confirms the card. A routine can never submit.
10. **Success is read back.** A submission counts as done only when every file name is read back from the LMS.
11. **Privacy.** No API key, authorization header or message text in logs. The new log lines carry no file names or paths. No new dependency.
12. **Docs and tests.** README, `.env.example`, this spec, unit tests, eval scenarios, and the full suite passes.

## Not implemented as written, or deviating

- The PRD wording "tidak bertanya pilihan matkul" holds when the assignment text is unambiguous. If two assignments tie (for example just "uas"), the bot asks once, on purpose.
- Size is checked per file, not as a total, because Moodle enforces a per-file limit (`maxbytes`); the Moodle `upload.php` script checks the size of each uploaded file against the site limit and the sum against the user quota.
- Telegram sends album items as separate messages sharing a `media_group_id`. The bot treats them as separate list items and does not wait for the whole album; "simpan semua" is the way to act on all of them.
- No prompt rule was added (chat prompt stays at 1074 words, limit 1080). The guidance is in the tool results (`AFTER_SAVE`, limit explanations).
- The eval harness uses stubbed handlers, so the new eval scenarios prove tool offering, call shape, stop at the card and answer criteria, not the real routing logic. The real logic is covered by unit tests (see `tests/test_multi_acceptance.py` for the scenario map).

## Unverified

- A real multi-file submission against the Example University LMS (the Moodle version, whether `maxfilesubmissions` and `filetypeslist` come back in `mod_assign_get_assignments` configs as the code expects, and whether uploading several files to one draft `itemid` works on that server).
- Real Telegram album behavior (order of delivery, `media_group_id` on documents, timing between items).
- Real LLM routing: whether the model calls `drive_upload` with `files`, and `lms_tugas_cek` with `files`, as the descriptions suggest. Offline evals use a scripted model.

## Environment (Coolify)

Only one new variable: `ATTACHMENT_MAX_ITEMS` (optional, default 10, range 1-30). Existing: `ATTACHMENT_TTL_MINUTES`, `DRIVE_MCP_BASE_URL`, `DRIVE_MCP_TOKEN`, `DRIVE_UPLOAD_MAX_MB`. No new secret, no new volume.

## Sources

Fetched while writing this spec:

- Moodle `webservice/upload.php` (MOODLE_404_STABLE, [source](https://raw.githubusercontent.com/moodle/moodle/MOODLE_404_STABLE/webservice/upload.php)): the `itemid` POST parameter is a draft id that "can be used to add a list of files to a draft area in separate requests", 0 generates a new one; a file whose name already exists in that draft is rejected with `filenameexist`; each file is checked against the site max size.
- Moodle `mod/assign/externallib.php` (MOODLE_404_STABLE, [source](https://raw.githubusercontent.com/moodle/moodle/MOODLE_404_STABLE/mod/assign/externallib.php)): `mod_assign_save_submission(assignmentid, plugindata)` returns warnings; a closed assignment returns the "duedatereached" notice.
- Moodle `mod/assign/submission/file/locallib.php` (MOODLE_404_STABLE, [source](https://raw.githubusercontent.com/moodle/moodle/MOODLE_404_STABLE/mod/assign/submission/file/locallib.php)): the plugin parameter is `files_filemanager`, "the id of a draft area containing files for this submission"; `submission_is_empty` counts the draft files.
- Telegram Bot API, `Message` object ([source](https://core.telegram.org/bots/api)): `media_group_id` is "the unique identifier inside this chat of a media message group this message belongs to".
- Python `difflib` ([source](https://docs.python.org/3/library/difflib.html)): `get_close_matches(word, possibilities, n=3, cutoff=0.6)` and `SequenceMatcher.ratio()`, where a ratio over 0.6 is a close match.

The Moodle pages `moodledev.io` function reference and `docs.moodle.org` file-handling page could not be fetched (not found or forbidden), so the Moodle facts above come from the source files.
