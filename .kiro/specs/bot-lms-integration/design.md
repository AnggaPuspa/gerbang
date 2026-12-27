# Design: LMS integration

## Modules (`app/lms/`)

| Module | Role |
|---|---|
| `config.py` | `LmsConfig` and `LMS_*` parsing |
| `client.py` | Moodle REST client: allowlist, POST body token, timeouts, backoff with jitter, typed errors |
| `parse.py`, `models.py` | Tolerant parsing of Moodle payloads into plain records |
| `schedule_source.py` | `ScheduleSource` chain: course payload, then optional JSON file (a Chromium worker is not built) |
| `store.py` | `lms.db`: `course`, `assignment`, `schedule`, `notified` (ledger), `sync_state`, `material` |
| `notify.py` | Reminder planning, ledger claim and release, quiet hours |
| `sync.py` | `LmsSync.run_once`: fetch, store, notify, materials, then `listeners` |
| `materials.py` | Tracking, search, opt-in download |
| `views.py`, `commands.py`, `format.py` | Text for commands, digest and `/ask` |
| `docs.py` | Hindsight sync docs and `snapshot.json` (this change) |

Scheduling: an APScheduler interval job in the existing process (`LMS_SYNC_INTERVAL_MINUTES`).

## Sync docs writer (`app/lms/docs.py`)

`LmsDocsWriter` is appended to `LmsSync.listeners` in `app/main.py` and runs after each successful sync. It renders all four files from `lms.db` as pure functions, then for each file compares the new content with the current file (read with no-follow) and writes only when different, using `capture.writer.atomic_write` (safe path, `O_NOFOLLOW`, temp file, fsync, `os.replace`). It does not create the folder. If the folder is missing or unwritable, it logs one warning (exception class only) and the sync is unaffected.

Determinism rules: sorted rows with explicit tie-breakers, absolute dates in WITA (`Minggu, 15 Juni 2025 23:59 WITA`), no timestamps, no relative words such as "besok". `snapshot.json` uses `sort_keys=True`, `indent=2`, UTF-8, `ensure_ascii=False` and a trailing newline.

Freshness: when `snapshot.json` content is unchanged, the bot calls `utime` on it. Its mtime therefore equals the last successful sync. The MD files are never touched when unchanged, so Hindsight does not re-ingest them.

Folder and mounts: `courses/_lms/` is mounted from `${LMS_DOCS_HOST_PATH}` to `/data/courses-lms` (`LMS_DOCS_DIR`). `_materi` keeps its own mount. Host prep: `mkdir -p` and `chown 1000:1000`.

Exclusion of `_` folders: `monitor.bridge.list_course_folders` skips course names that start with `_`. `study.courses._courses_from_hindsight` skips them. `study.refresher.load_candidates` drops facts whose document is under `courses/_*/`, so the quiz and refresher never use schedule or assignment docs. `matkul_of` itself is unchanged (it is a pure path helper).

## `snapshot.json` schema (version 1)

Consumed by the MCP tools in `gerbang-drive` (read-only). Incompatible changes bump `schema_version`. Readers must ignore unknown keys and fail soft on a different `schema_version`.

```json
{
  "schema_version": 1,
  "timezone": "Asia/Makassar",
  "courses": [
    {"id": 11, "shortname": "WEB", "name": "Pemrograman Web"}
  ],
  "schedule": [
    {"course_id": 11, "course": "Pemrograman Web", "day": 2, "day_name": "rabu",
     "start": "13:00", "end": "15:00", "room": "Lab 1"}
  ],
  "assignments": [
    {"id": "assign:5", "course_id": 11, "course": "Pemrograman Web", "name": "Tugas 1",
     "deadline_ts": 1750003140, "deadline": "2025-06-15T23:59+08:00", "url": ""}
  ],
  "materials": [
    {"key": "11:600:/slide.pdf", "course_id": 11, "course": "Pemrograman Web",
     "section": "Bab 1", "name": "Slide", "type": "resource", "file_name": "slide.pdf",
     "mimetype": "application/pdf", "size": 1024, "time_modified": 1749000000}
  ]
}
```

Field notes:

- `day`: 0 = Monday ... 6 = Sunday. `day_name` is the lowercase Indonesian name (`senin` ... `minggu`).
- `start`, `end`: `HH:MM` in WITA. `end` and `room` may be empty strings.
- `deadline_ts`: epoch seconds (UTC). `deadline`: ISO 8601 in WITA with `+08:00`, minute precision.
- `assignments` holds only items still pending (submitted items disappear from the API). Sorted by `deadline_ts`, course, name, id.
- `courses` is sorted by name then id. `schedule` by `day`, `start`, course, id. `materials` by course, section, name, key.
- `materials[].url` is not provided: file URLs are never written. `size` is bytes (0 if unknown). `time_modified` is epoch seconds (0 if unknown).
- There is no `generated_at`. Staleness is read from the file mtime, which is refreshed on every successful sync.
- Never contains the token, user id or file URLs.

## Failure behavior

| Case | Result |
|---|---|
| Docs folder missing or unwritable | One warning, sync unaffected |
| Target file is a symlink | Refused, nothing written outside the folder |
| Sync fails or token error | Listeners do not run, last good docs stay |

## Token keepalive

`LmsSync.keepalive()` runs from its own APScheduler interval job (`lms_keepalive`, `LMS_KEEPALIVE_INTERVAL_HOURS`, jitter 300 s), registered only when the token is set and `LMS_KEEPALIVE_ENABLED` is true. It takes the same lock and uses the same client (timeout, backoff, jitter) to call `core_webservice_get_site_info`. Order of checks: paused for this token fingerprint, then recent `last_ok_ts` within the interval (skip), then the call. Token errors reuse `paused_token_fp`. Other failures increment `keepalive_failures`; the third and later send one alert, spaced by `ALERT_COOLDOWN_MINUTES` (`keepalive_alert_ts`). Success resets the counter. No new process or dependency. The real idle expiry of the token is unverified (server-side Moodle setting); use `scripts/lms_probe.py` to check.
