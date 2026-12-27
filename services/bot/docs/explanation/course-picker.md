# Course picker (`/matkul`)

`/matkul` shows buttons: **Semua Matkul** first, then one button per course, two per row, 8 per page with Previous/Next. The active course has a check mark and is remembered across restarts.

- **How courses are found:** each direct subfolder of `courses/` is a course (for example `courses/datamining/`). The bot reads gerbang-drive's `bridge.db` every time the picker opens, so there is no course list to configure. If `bridge.db` cannot be read, it falls back to the folder names in Hindsight facts and notes that the list may be incomplete. Files placed directly under `courses/` count only for Semua Matkul.
- **New folders:** a new folder appears as a button once it contains at least one file known to gerbang-drive. An empty folder does not show up yet.
- **Quiz scope:** `/quiz` and `/refresher` use the active course. With no active course, they show the picker first, and tapping a course sends the quiz right away. Quiz messages show the course name in the header. A course with no processed facts yet gets a "no material yet" reply (it says so if files exist but processing is not finished) plus the picker.
- **Rotation:** facts used in the last 30 days are skipped. When fewer than 4 unused facts remain in the chosen course, only that course's history is reset.
- **Scheduled refresher:** the Migrated_Refresher routine (see Routines) uses the active course. With no active course, or if it has no processed facts, it uses Semua Matkul. It never shows the picker, and a failure is logged and skipped for that run.
