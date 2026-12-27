# Design: multi-attachment routing

## Attachment list (`app/uploads/recent.py`)

`RecentAttachments` keeps, per chat, a list of `RecentItem` (index, file_id, unique id, kind, name, size, `uploads` folder to path, snippet, `routing_checked`). Indices increase and are not reused. Dedupe uses the Telegram `file_unique_id` (else `file_id`) and keeps saved paths. The oldest item is dropped beyond `ATTACHMENT_MAX_ITEMS`, each item expires on its own, `clear` empties the list and restarts numbering. Telegram delivers an album as separate messages, so each message adds one item (the `media_group_id` is not stored). `handlers._recent_line` renders one numbered row per item (name, size, type, age, "sudah disimpan ke <path>"), `ToolContext.recent` stays the latest item.

## drive_upload (`app/agent/tools_upload.py`)

- `files` selects items (index, `#n`, name part, `semua`). One item: the old single reply plus `AFTER_SAVE` (no send-back offer, one next step allowed). Several: `Tersimpan N dari M file:` plus one line per file, failures per file, one folder question at most.
- Folder routing is the pure module `app/uploads/folder_choice.py` (`course_ref`, `match_course`, `pick_folder`, `course_of_folder`). Order: explicit folder (kept when the user message names it, via `ToolContext.user_text`; a folder the user did not name is a model guess and is replaced when the cover names another course; high conflict uses the content folder with a note, medium conflict asks once naming both), content (cover, first page), topic (recent real user turns only: file-received rows and bot replies are skipped), file name, general folder, else `ASK_FOLDER`. Active courses come from the LMS store; with the LMS off there are no courses, so the result is the general folder or one question; existing Drive folders only supply spelling. Existing folders are reused by squashed slug (`datamining` equals `data-mining`). Matching uses exact, substring, prefix, abbreviation and `difflib` ratio, with all-words matching and a tie rule.
- The guard (`app/agent/guards.py::_upload_saved`) counts a drive_upload as a success for single, routed (`Folder:` note first) and batch results (`Tersimpan N dari M` with N above 0). Before this check a routed or batch save was wrongly treated as unsaved and the model's "tersimpan" claim was replaced.

## Multi-file submit (`app/lms/submit.py`, `app/agent/tools_lms_submit.py`)

- `app/lms/task_match.py::match_assignments`: every query word must match a word of the course or task name (exact, substring, prefix, abbreviation, `difflib`); results within 0.06 of the best score are all returned so `lms_tugas_cek` asks once.
- `lms_tugas_cek` takes `files` (`[{source, drive_path, attachment}]`). Without it the discovery order is: the attachment of this message (a note lists other recent files, never added silently), the remembered items (saved Drive copy preferred, else Telegram), the Drive folder `courses/<matkul>` (one file auto, several one question). The plan JSON in the LMS store holds `files`; old single-file plans are still readable.
- Limits: `AssignRules.max_files`, per-file type and size, duplicate names. Too many files returns guidance (choose or zip) and no plan.
- `lms_tugas_kumpul` is a risky tool: the card lists all files and nothing is sent before the user confirms. On confirmation every file is uploaded to the same draft `itemid` (the first upload returns it, the others pass it), one `mod_assign_save_submission` with `plugindata.files_filemanager` follows, and the status is read back; success needs every file name present.

## Router (`app/agent/router.py`)

`select_groups` adds `drive` when an LMS submit verb (kumpul, ngumpul, submit) appears with a reference to existing files (kedua, semua, dua, itu, ini, tadi, berkas), so "kumpulkan kedua tugas ini ke uas entre" offers both groups even when the attachment is no longer live. `AGENT_TOOL_FILTER=false` still offers everything.

## Privacy

New log lines carry the exception type only. No file names, paths, text, keys or headers. The `httpx` library logs request URLs at INFO (including upload paths) as it did for single uploads before this change; only the application loggers are asserted clean in `tests/test_multi_acceptance.py`.

## Evals

Nine scenarios in `app/agent/evals/scenarios.py` (names under "several attachments" at the end) with `drive_upload` added to the stub world (real name, schema and risk). `baseline.json` is the recorded legacy score and was not regenerated, because the suite test only requires the new harness to meet or beat it.
