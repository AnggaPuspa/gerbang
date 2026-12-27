# Requirements: LMS integration

## Introduction

`gerbang-bot` reads the user's Moodle LMS (read-only) and turns it into schedule and assignment commands, deadline reminders, `/ask` context, and Markdown docs that Hindsight ingests. A sibling change in `gerbang-drive` exposes the same data as read-only MCP tools through `snapshot.json`.

## Requirements

1. **Read-only data source.** The bot calls Moodle REST by POST with the token in the body. Only these functions are allowed: `core_webservice_get_site_info`, `core_enrol_get_users_courses`, `core_course_get_contents`, `core_course_get_courses_by_field`, `core_calendar_get_action_events_by_timesort`, `core_course_get_enrolled_courses_by_timeline_classification`, `mod_assign_get_assignments`, `mod_assign_get_submission_status`. Any other function raises.
2. **Secrets.** The token comes only from `LMS_WS_TOKEN`, is redacted from logs, and never appears in the docs or `snapshot.json`. A missing token disables LMS and the bot still starts. An invalid `LMS_*` value stops startup with a log line naming the variable.
3. **Token errors.** `invalidtoken`, `invalidtokensession`, `usernotfullysetup` and `suspended` pause syncing and send one Telegram warning until the token changes.
4. **Storage.** Data lives in `/state/lms.db`, separate from `bot.db`, with its own schema version.
5. **Commands.** `/jadwal`, `/tugas`, `/materi`, `/lms` (status, sync, snooze). Existing routing (capture, `/catat`, `/ask` follow-up, `/routine`, quiz) is unchanged.
6. **Notifications.** New-assignment notice and staged reminders (default 72 h and 24 h), claimed in a ledger keyed by assignment, stage and deadline. Quiet hours defer notices. The first sync is a baseline.
7. **Routine kind `lms`.** Daily digest of today's schedule and pending assignments, no LLM call.
8. **`/ask` context.** For LMS questions, a deterministic block from `lms.db` is added to the context. No extra LLM call.
9. **Materials.** Items are tracked as metadata. Download is opt-in (`LMS_MATERI_DOWNLOAD_ENABLED`) with a size cap, safe names, same-host https only, and a per-run cap.
10. **Sync docs.** After each successful sync the bot writes `jadwal.md`, `matkul-aktif.md`, `tugas-status.md` and `snapshot.json` into `courses/_lms/`. Content is deterministic and an unchanged file is not rewritten.
11. **Bot-managed folders.** Folders under `courses/` that start with `_` are not courses. `/matkul`, `/quiz`, `/refresher`, `bridge.list_course_folders` and Hindsight-derived course names ignore them.
12. **Mounts.** `_lms` and `_materi` are separate writable mounts. Nothing else gains write access.
13. **Resources.** The bot stays under 150 MiB and adds no heavy dependency (no Chromium).
14. **Docs and tests.** README, `.env.example` and this spec are updated. The full test suite passes.
15. **Token keepalive.** A separate interval job (`LMS_KEEPALIVE_ENABLED`, default true when `LMS_WS_TOKEN` is set; `LMS_KEEPALIVE_INTERVAL_HOURS`, default 6, 1-168, with jitter) makes one `core_webservice_get_site_info` call so an idle token does not expire. It ignores quiet hours, is silent on success, and is skipped when a sync succeeded within the interval or syncing is paused for the current token. A rejected token reuses the pause and sends one warning asking for a new token. Transient failures are logged; after 3 in a row one Telegram alert is sent, at most once per `ALERT_COOLDOWN_MINUTES`. The last result is kept in `sync_state` (`keepalive_ts`, `keepalive_status`) and shown by `/lms`. The real idle expiry is configured server-side in Moodle and is unverified; `scripts/lms_probe.py` can help check it.
