# Design: semester course folders

## Modules
| Module | Role |
|---|---|
| `app/lms/course_names.py` | `clean_course_name`, `normalize_course(fullname, shortname, idnumber, category, startdate) -> CourseInfo(clean_name, slug, code, semester)` |
| `app/lms/semester.py` | `Semester(year, term)`, label, code and date detection, `current_semester` |
| `app/lms/course_plan.py` | `plan_courses(courses, now) -> [PlannedCourse]` with `path = courses/<semester>/<slug>` |
| `app/uploads/course_match.py` | Pure matcher: scores, margin, ambiguity, candidates |
| `app/uploads/folder_choice.py` | `CourseRef` (name, code, semester), `route()`, `pick_folder()`, `course_of_folder()` |
| `app/uploads/folder_ensurer.py` | `DriveFolderEnsurer`: Drive MCP `create_folder`, cache, timeouts, `EnsureReport` |
| `app/uploads/legacy_folders.py` | Read-only scan of old flat folders (ro mount), `/lms folder` report |
| `app/agent/upload_routing.py` | Evidence for `drive_upload` (LMS courses, topic, legacy folders), ask texts, redirect of flat folders |
| `app/lms/sync.py` | After a successful sync: `folder_ensurer.ensure(plan_courses(...))`, line in `SyncResult.folders` |

## Data
`Course` gains `idnumber`, `category` (Moodle `categoryname` when present) and `startdate`. `lms.db` migration v4 adds the three columns to `course` (defaults empty, so old rows keep working). They are read from `core_enrol_get_users_courses`.

## Normalization rules (`course_names.py`)
Order: leading code with separator, bracketed text containing a year or ganjil/genap/gasal, year/semester/period-code text, code like `CS23A0101`, `Kelas <label>`, trailing `Kelas <x>`, shift words (`pagi|siang|sore|malam|reguler|karyawan|eksekutif`, optional number), `(A)` or `- A` suffix, trailing class code (`[A-Z]{1,2}\d`, only after at least one more word). Result is trimmed of separators; all-caps names are title-cased. Not removed: plain numbers (`Algoritma 2`), roman numerals (`Basis Data II`), a lone trailing letter without digit. Cleaning is idempotent. Fewer than 3 characters or no letter means unusable (`""`), and then the short name is tried.

## Semester rules (`semester.py`)
Label before code before start date. Label regex families: `<year>[/-<year>] <term>` and `<term> [TA] <year>[/<year>]`; `gasal` is ganjil. Code: standalone `(19|20)dd` + `1|2`. Year range 2000-2100. Start date (UTC): month >= 8 ganjil of that year, January ganjil of the previous year, February-July genap of the previous year. Per set of active courses (`course_plan.plan_courses`): a course with a label or code uses it; one without joins the majority of the labelled courses (tie: latest `(year, ganjil < genap)`); only when no course has a label or code does each course use its own start date (a course without one joins the dated majority); then the clock date, then `tanpa-semester`. This keeps one real semester in one folder even though labels and the start-date rule number years differently.

## Matching (`course_match.py`)
Every non-generic word of the clean name must be found in the text. Word score: exact 1.0; prefix of 5+ letters 0.92; abbreviation (subsequence, same first 3 letters, name word 8+ letters) 0.88; typo ratio >= 0.84 with same first letter and length gap <= 3 (never for words with digits). Whole name as one word: exact 1.0, or typo ratio >= 0.88 (same trailing level). Initials of names with 3+ words: 0.82 when unique. A trailing number or numeral may be missing (penalty 0.10) unless the text names another level. A course code in the text is exact. Decision: best score >= 0.80; a runner-up within 0.08 is ambiguous unless its words are a strict subset of the best name (`Pemrograman Web` inside `Pemrograman Web Lanjutan`); the same course in two classes counts once. Confidence: high only for exact matches (exact word or whole name).
`route()` keeps the tier order. A lone medium-confidence content match (typo, abbreviation, initials) is used as before (PR #29 behavior) and the reply names the folder and the reason so the user can correct it; asking on every typo would make covers with small misspellings unusable. A runner-up within the margin always asks. If a stronger tier is ambiguous, a weaker tier may only pick one of the candidates, otherwise the result is "ask".

## Upload flow (`tools_upload.py`)
1. Evidence: `route()`. Folder given by the user or model: conflict check against the cover (as before), then `redirect_flat`: a flat `courses/<x>` of an active course is redirected to its semester folder unless the user named it and it exists in Drive.
2. No folder, no choice, candidates: ask listing candidates with folders. No folder, no choice, course words and LMS courses known: ask listing active courses. Otherwise the previous rules.
3. Final path `courses/<semester>/<slug>/<file>`; the upload endpoint creates missing parents (lazy creation).

## Ensurer (`folder_ensurer.py`)
Calls `create_folder` through the existing `McpClient` (`bundle.mcp_client`, resolved lazily). Only paths accepted by `safe_course_path` (`courses/<semester>[/<slug>]`, lowercase kebab segments, so `_lms` and `_materi` can never be sent). Per call 15 s, per run 60 s, max 100 folders, stop after 2 consecutive failures, in-memory cache 6 h (entry dropped on error), one run at a time. `COURSE_FOLDERS_ENSURE_ENABLED=false` or no MCP client returns a disabled report (no line in `/lms sync`).
The ensure runs inside `LmsSync.run_once` after the sync is recorded and outside the sync lock, so a slow Drive delays only the end of the job (bounded at 60 s) and never the data update.

## Other consumers
- `_materi/<matkul>` and `.../soal/` use `materials.course_dir` (clean slug).
- `/matkul` helper `matkul_of` skips a semester folder (`courses/<semester>/<matkul>/...` gives `<matkul>`).
- `tools_lms_submit._discover_drive` also scans `courses/<semester>/<course>`.
- `task_match.match_assignments` matches against the clean course name.

## Sources used
- Python `difflib.SequenceMatcher.ratio()` is `2*M/T`; the docs call values over 0.6 close matches, so the thresholds here (0.84 per word, 0.88 per whole name) are deliberately stricter: https://docs.python.org/3/library/difflib.html (fetched).
- gerbang-drive `create_folder` (idempotent, `created` / `exists`, creates missing parents, protects `courses/_lms`): read in `gerbang-drive/app/writer.py` and `app/mcp_server.py` (local clone).
- Moodle course fields (`fullname`, `shortname`, `idnumber`, `category`, `startdate`, `enddate`) as in the `core_enrol_get_users_courses` response; the Moodle docs page could not be fetched in this session, so the field names come from the task brief and the existing fixtures. Real Example University payload shapes are unverified.
- No web search tool was available; fuzzy matching and idempotent create follow the existing patterns in `app/lms/task_match.py` and `app/uploads/`.
