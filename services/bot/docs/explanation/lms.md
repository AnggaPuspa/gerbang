# LMS

Moodle course data in the bot: materials, schedule, assignments and the sync docs for Hindsight.

## LMS course materials (`/materi`)

While LMS is enabled, the bot lists every file and link of your courses (`core_course_get_contents`) in `lms.db`. The first sync is a baseline: it records what exists and never downloads or announces it. `/materi` searches that list.

Downloading is **opt-in** (`LMS_MATERI_DOWNLOAD_ENABLED=true`, default `false`). Only items that appear after the baseline are downloaded. Safeguards: only `https` URLs on the `LMS_BASE_URL` host, the token travels in the POST body (never the URL or logs), redirects are not followed, size cap `LMS_MATERI_MAX_MB` (default 20), at most `LMS_MATERI_MAX_PER_RUN` files per sync (default 5), only `.pdf`, `.docx`, `.txt` and `.md` (the formats Drive-MCP ingests), sanitized file names (`<matkul>/<name>-<module id>.<ext>`), atomic no-follow writes, 3 attempts per file.

Downloads need a second writable mount (commented out in `docker-compose.yml`; uncomment it only after the host prep, so Docker does not create a root-owned folder) because `courses/<matkul>/` is not writable from the bot. The compose file mounts `${LMS_MATERI_HOST_PATH}` (default `.../data/courses/_materi`) at `/data/courses-materi`. Host prep, once, before enabling: `mkdir -p <path> && chown 1000:1000 <path>`. Files land in `courses/_materi/<matkul>/`. gerbang-drive auto-ingests only `courses/_lms`, so these files are not ingested into Hindsight automatically. Courses whose folder starts with `_` are not offered by `/matkul`, so these files are not offered in the quiz picker. This is a deliberate deviation from the original design (`courses/<matkul>/`): the bot has no write access to the course folders, and course names slugged from Moodle would not match existing folder names. Files are streamed to a temp file, so memory use does not grow with file size.

## LMS integration (Moodle, read-only)

With `LMS_WS_TOKEN` set, the bot syncs your courses, assignments and materials from Moodle REST (POST, token in the body only) into `/state/lms.db` every `LMS_SYNC_INTERVAL_MINUTES` (default 60). Without the token the integration is off and the rest of the bot works as before. Only a fixed allowlist of read-only Moodle functions can be called.

- **Reminders:** a notice for a new assignment and staged reminders (`LMS_REMINDER_STAGES_HOURS`, default `72,24`). Each stage is sent once per deadline, merged into one message, deferred (not dropped) during quiet hours (`22:00` to `06:00` WITA). The first sync only records a baseline.
- **Token errors:** an invalid or expired token pauses syncing and sends one Telegram warning. Change `LMS_WS_TOKEN` and restart to resume.
- **Keepalive:** your report is that the LMS mobile token goes idle and expires without activity. A separate job (`lms_keepalive`, every `LMS_KEEPALIVE_INTERVAL_HOURS`, default 6, with up to 5 minutes of jitter) makes one read-only `core_webservice_get_site_info` call. It is silent on success, ignores quiet hours, and is skipped when a sync succeeded within the same window (the sync already counts as activity) or when syncing is paused for the current token. A rejected token pauses syncing and sends one warning telling you to renew it. Network failures are only logged; after 3 in a row you get one Telegram alert, repeated at most every `ALERT_COOLDOWN_MINUTES`. `/lms` shows the last keepalive. `LMS_KEEPALIVE_ENABLED=false` turns it off. **Unverified:** the real idle expiry of the token is set server-side by Moodle and has not been confirmed; `scripts/lms_probe.py` can help check it (for example by probing the token after a long idle period). The 6 hour default is a guess, lower it if the token lapses sooner.
- **Schedule:** read from the course payload when present, otherwise from the optional `LMS_SCHEDULE_FILE` (JSON). Not verified against the real LMS yet, run `scripts/lms_probe.py` to inspect the payload.

### Hindsight sync docs (`courses/_lms/`)

After each successful sync the bot writes four files into `courses/_lms/`: `jadwal.md`, `matkul-aktif.md`, `tugas-status.md` (ingested by gerbang-drive into Hindsight, so `/ask` and other clients can answer from them) and `snapshot.json` (read by the MCP tools, not ingested). The content is deterministic: sorted, absolute dates (for example `Minggu, 15 Juni 2025 23:59 WITA`), no timestamps and no relative phrases. A file whose content did not change is not rewritten, so Hindsight does not re-ingest it and no LLM quota is spent. The only exception is the mtime of `snapshot.json`, which is refreshed on every successful sync so readers can detect a stale snapshot. The schema of `snapshot.json` is in `.kiro/specs/lms-integration/design.md`.

This needs one more writable mount: `${LMS_DOCS_HOST_PATH}` (default `/data/coolify/services/<service-uuid>/data/courses/_lms`) at `/data/courses-lms` (`LMS_DOCS_DIR`). If the folder is missing or not writable, the bot logs one warning and keeps working. `LMS_DOCS_DIR=off` disables the docs.

Folders under `courses/` whose name starts with `_` (`_lms`, `_materi`) are bot-managed. `/matkul`, `/quiz`, `/refresher` and the course list ignore them.
