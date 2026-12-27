# Tasks: semester course folders

- [x] 1. Course name cleaning and `CourseInfo` (`app/lms/course_names.py`, `tests/test_course_names.py`)
- [x] 2. Semester detection, current semester, folder plan (`app/lms/semester.py`, `app/lms/course_plan.py`, `tests/test_course_names.py`)
- [x] 3. `Course` fields and `lms.db` migration v4 (`app/lms/models.py`, `parse.py`, `store.py`)
- [x] 4. Matcher with look-alike guards, ambiguity and candidates (`app/uploads/course_match.py`, `tests/test_course_match.py`)
- [x] 5. Router and `drive_upload` use the semester path, ask with candidates, redirect flat folders (`app/uploads/folder_choice.py`, `app/agent/upload_routing.py`, `app/agent/tools_upload.py`, `tests/test_folder_choice.py`)
- [x] 6. `DriveFolderEnsurer` and sync hook, `/lms sync` line, `COURSE_FOLDERS_ENSURE_ENABLED` (`app/uploads/folder_ensurer.py`, `app/lms/sync.py`, `app/main.py`, `tests/test_course_folders_sync.py`)
- [x] 7. Legacy folder report `/lms folder` (read-only) (`app/uploads/legacy_folders.py`)
- [x] 8. Clean slug in `_materi` and `soal`, `/matkul` helper, submit discovery, assignment match
- [x] 9. Eval scenarios (one added, one updated), README, `.env.example`, this spec
- [ ] 10. Manual, on the VPS (below)

## Manual verification
1. Set `MCP_SERVER_URL` (Drive MCP) and make sure the Gerbang Drive MCP server has `DRIVE_WRITE_ENABLED=true`. Redeploy the bot.
2. Send `/lms sync`. The reply ends with `Folder Drive: N dibuat, M sudah ada, K gagal`. Run it again: `0 dibuat`.
3. List `courses/` with the Drive MCP `list_files`: one `<year>-<ganjil|genap>` folder with one folder per active course, no `pagi1` or `sore1` in a name. `_lms` and `_materi` are unchanged, old flat folders are still there.
4. Send a PDF whose cover names a course; `simpan ke drive`. The path is `courses/<semester>/<matkul>/...`.
5. Send a file with no course clue and the words "tugas kuliah": the bot asks which course, saves nothing before the answer.
6. Say `simpan ke courses/datamining` (an old folder): it is used as written.
7. `/lms folder` lists the old folders and the folder each could move to.
8. Turn the Drive MCP write mode off and send `/lms sync`: the sync still reports success, with `gagal` in the folder line; an upload still works.
9. Check the bot log: only counts in the `course folders ensured` line, no course names or paths.
