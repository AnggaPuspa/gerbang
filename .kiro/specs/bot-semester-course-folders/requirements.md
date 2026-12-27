# Requirements: semester course folders

Goal: `courses` folders and upload routing follow the active LMS courses and their semester, with no hardcoded course names.

## Problem
1. LMS class labels (`PAGI1`, `SORE1`, `Kelas ...`) stay in the normalized course name, so matching is weak (`Pemrograman Mobile` vs `Pemrograman Web Lanjutan`, `Big Data` vs `Data Mining`) and new folders such as `entrepreneur-pagi1` appear.
2. An LMS sync does not create course folders in Drive; they appear only after an upload.
3. All course folders sit flat under `courses/`, so a new semester mixes with the old one.

## Requirements
1. **Normalization.** Strip class and schedule labels, course codes and semester text from LMS course names, generically (regex families, no course list). Keep numbers and numerals that belong to the name. Extract the semester from a text label (`(2026 Ganjil)`, `(2026 Genap)`, `2026/2027 Genap`, `Gasal`) or a period code (`20261`, `20262`) as `<year>-<ganjil|genap>`; unreadable semester gets a safe fallback and never a broken name.
2. **Structure.** Course folders are `courses/<year>-<ganjil|genap>/<slug>/`. `courses/_lms/` stays in place (auto-ingest). `courses/_materi/` stays separate (it uses the clean slug). Old semester folders are never deleted when a new semester starts.
3. **Ensure on sync.** After every LMS sync the folders of all active courses exist in Drive. Idempotent, no duplicates, existing files untouched. A Drive or MCP failure never fails the sync.
4. **Routing.** Matching uses clean names. Spelling variants (`datamining`, `data-mining`, `entreprenour`) map to one folder. Evidence order unchanged: user choice, cover or content, conversation topic, file name. An existing folder is never a reason to choose a course. If the course is not certain the bot asks before saving.
5. **Old data.** No automatic move or delete. New uploads for active courses use the semester structure; old files stay.

## Acceptance
1. Class label variants give a clean name and the right semester slug.
2. Look-alike active courses match the right course, including typos and names without spaces.
3. Sync creates all active course folders under the current semester and is idempotent.
4. A semester rollover creates the new folders, sends new uploads there, leaves the archive intact.
5. A file with no clear course is never thrown into a course folder.

## Decisions on open points
- Semester year is the first year in the label or code (`2026/2027 Genap` is `2026-genap`). Start-date rule uses the academic year (Aug-Dec ganjil, Jan ganjil of previous year, Feb-Jul genap of previous year).
- A course without a readable semester joins the majority semester of the active courses (tie: latest), then the current date's semester, then `tanpa-semester`.
- A file about courses with no named course: ask when LMS courses are known (before: general `courses` root). Without LMS courses the old behavior stays.
- An explicit user-named existing legacy folder is used as written. Any other flat `courses/<course>` of an active course goes to the semester folder.
- Legacy folders are only listed (`/lms folder`), never migrated by the bot.
